#!/usr/bin/env bash
# The slow formal gate, sandboxed (the DEFAULT): the registered Quint checks run inside
# the effective-formal container with NO network, a read-only spec mount, and a
# tmpfs workdir — the npm dependency graph and the fetched Apalache/TLC jars
# never execute with network access or a view of the host filesystem.
#
# Image: build once per device with
#   podman build -t effective-formal:0.35.0-0.62.4 infra/formal/
# The build itself enforces the supply chain: npm ci --ignore-scripts against
# the lockfile, and the Apalache jar sha256-checked against infra/formal/PIN.txt
# (the build FAILS on mismatch, so a running image implies a verified jar).
set -eo pipefail
cd "$(dirname "$0")/.."
IMG=effective-formal:0.35.0-0.62.4

# The check LIST is shared with the host fallback (scripts/formal_verify.sh) so the two gates
# run the same checks.
# FORMAL_REGISTRY names another list, as a test of the gate itself does.
# shellcheck source=scripts/formal_checks.sh
source "${FORMAL_REGISTRY:-scripts/formal_checks.sh}"

# FORMAL_MEMORY bounds each container's memory, so a check that outgrows it is killed inside its
# own container. Unbounded checkers side by side can exhaust the host's memory, and a kill of
# podman's pause process stops every container on the machine. TLC's heap is half the bound, set
# through quint's `--tlc-config`, since quint otherwise starts TLC with `-Xmx8G`. Apalache
# compiles the model for TLC and keeps running beside it. `JVM_ARGS` limits its heap to a quarter
# of the bound; its launcher's own limit is 4 GB. Native memory, Node, and the workdir share the
# rest.
MEMORY=${FORMAL_MEMORY:-3g}
LIMITS=(--memory="$MEMORY" --memory-swap="$MEMORY" -e JVM_ARGS=-XX:MaxRAMPercentage=25)

podman image exists "$IMG" || {
    echo "formal-verify-container: image $IMG not built — run:" >&2
    echo "  podman build -t $IMG infra/formal/" >&2
    exit 1
}

# The settings file for a check on TLC; nothing for one on Apalache.
tlc_config() { [[ $1 == *--backend=tlc* ]] && echo --tlc-config=/tlc/tlc.json; true; }

run() {
    echo "==> quint $*"
    local t0=$SECONDS
    podman run --rm --network=none "${LIMITS[@]}" \
        -v ./formal/quint:/spec:ro,z \
        --tmpfs /work:rw,size=512m \
        "$IMG" "$@" $(tlc_config "$*") || return  # errexit is off in run_check's `||`
    echo "    (done in $((SECONDS-t0))s)"
}

# A check that must pass. quint exits 0 on an observation it looked for and missed, so a run with
# `--search-observations` must also list each one reached (`all_observed`, in the registry).
run_check() {
    local out rc=0
    out=$(run "$@" 2>&1) || rc=$?
    echo "$out"
    (( rc == 0 )) || exit "$rc"
    if [[ " $* " == *" --search-observations "* ]] && ! all_observed "$out"; then
        echo "    OBSERVATIONS FAILED: quint reached no observation, or missed one" >&2
        exit 1
    fi
}

# A check that must FAIL with a counterexample. A zero exit means the counterexample vanished,
# and a non-zero exit without one means quint never checked the property.
run_expect_violation() {
    local file="$1" args="$2" what="$3"
    echo "==> [expect violation] $file $args — $what"
    local out
    # shellcheck disable=SC2086
    if out=$(podman run --rm --network=none "${LIMITS[@]}" -v ./formal/quint:/spec:ro,z --tmpfs /work:rw,size=512m \
           "$IMG" verify "$file" $args $(tlc_config "$args") 2>&1); then
        echo "    GUARD FAILED: $what, but the check PASSED" >&2
        exit 1
    fi
    if ! grep -qF "$FORMAL_COUNTEREXAMPLE" <<< "$out"; then
        echo "    GUARD FAILED: $what, but quint found no counterexample:" >&2
        tail -3 <<< "$out" >&2
        exit 1
    fi
    echo "    violated, as it must"
}

# A tooth: copy the model, flip its design toggle to the known-buggy value, assert the checker
# still finds the counterexample.
run_tooth() {
    local file="$1" from="$2" to="$3" args="$4" what="$5"
    echo "==> [tooth] $file: $from -> $to — $what"
    local dir
    dir=$(mktemp -d)
    chmod 755 "$dir"
    sed "s/$from/$to/" "formal/quint/$file" > "$dir/bug_$file"
    cp formal/quint/common.qnt "$dir/"  # the module the models import
    chmod 644 "$dir"/*.qnt
    local out
    # shellcheck disable=SC2086
    if out=$(podman run --rm --network=none "${LIMITS[@]}" -v "$dir":/spec:ro,Z --tmpfs /work:rw,size=512m \
           "$IMG" verify "bug_$file" $args $(tlc_config "$args") 2>&1); then
        echo "    TOOTH FAILED: $what, but the check PASSED" >&2
        rm -rf "$dir"; exit 1
    fi
    rm -rf "$dir"
    if ! grep -qF "$FORMAL_COUNTEREXAMPLE" <<< "$out"; then
        echo "    TOOTH FAILED: $what, but quint found no counterexample:" >&2
        tail -3 <<< "$out" >&2
        exit 1
    fi
    echo "    broke, as it must"
}

# The entries are independent and run concurrently, at most JOBS at once: FORMAL_JOBS, or by
# default as many as the available memory holds at FORMAL_MEMORY each, up to the core count. Each
# entry's output goes to a file of its own, printed in registry order once all have run, and the
# gate lists every entry that failed.
per=$(numfmt --from=iec "${MEMORY^^}")
avail=$(( $(awk '/^MemAvailable:/ {print $2}' /proc/meminfo) * 1024 ))
fit=$(( avail / per )); (( fit >= 1 )) || fit=1
JOBS=${FORMAL_JOBS:-$(( fit < $(nproc) ? fit : $(nproc) ))}
[[ $JOBS =~ ^[1-9][0-9]*$ ]] || { echo "formal-verify-container: FORMAL_JOBS must be a positive integer" >&2; exit 1; }
logs=$(mktemp -d)
trap 'rm -rf "$logs"' EXIT

# TLC's settings, mounted into every container: the heap above, and the cores shared among the
# jobs, since TLC otherwise starts a worker per core in each of them.
workers=$(( $(nproc) / JOBS )); (( workers >= 1 )) || workers=1
mkdir "$logs/tlc"
printf '{"maxHeap": "-Xmx%dm", "workers": "%d"}\n' $(( per / 2 / 1048576 )) "$workers" > "$logs/tlc/tlc.json"
chmod -R a+rX "$logs"
LIMITS+=(-v "$logs/tlc":/tlc:ro,z)
entries=()
for c in "${FORMAL_CHECKS[@]}"; do entries+=("check|$c"); done
for v in "${FORMAL_EXPECT_VIOLATION[@]}"; do entries+=("violation|$v"); done
for t in "${FORMAL_TEETH[@]}"; do entries+=("tooth|$t"); done

entry() {
    local kind=${1%%|*} rest=${1#*|}
    case $kind in
        check)
            # shellcheck disable=SC2086
            run_check $rest ;;
        violation)
            IFS='|' read -r file args what <<< "$rest"
            run_expect_violation "$file" "$args" "$what" ;;
        tooth)
            IFS='|' read -r file from to args what <<< "$rest"
            run_tooth "$file" "$from" "$to" "$args" "$what" ;;
    esac
}

t0=$SECONDS
for i in "${!entries[@]}"; do
    while (( $(jobs -rp | wc -l) >= JOBS )); do wait -n || true; done
    # The entry runs under `set -e` in a subshell of its own, and its exit status is written to a
    # file, since `wait -n` above may already have reaped it.
    ( set +e; start=$SECONDS; ( set -e; entry "${entries[$i]}" ); rc=$?
      echo "    (entry took $((SECONDS-start))s)"; echo "$((SECONDS-start))" > "$logs/$i.secs"
      echo "$rc" > "$logs/$i.rc" ) > "$logs/$i.log" 2>&1 &
done
wait
failed=()
for i in "${!entries[@]}"; do
    [[ $(cat "$logs/$i.rc" 2>/dev/null) == 0 ]] || failed+=("$i")
    cat "$logs/$i.log"
done
if (( ${#failed[@]} )); then
    echo "formal-verify (container): ${#failed[@]} of ${#entries[@]} entries FAILED:" >&2
    for i in "${failed[@]}"; do echo "  ${entries[$i]}" >&2; done
    exit 1
fi
# Each entry's time and the total go to the timing log, which reports the run against the ones
# before it (scripts/formal_timing.py).
recipe=formal-verify
[[ -z $FORMAL_REGISTRY ]] || recipe="formal-verify:$(basename "$FORMAL_REGISTRY" .sh)"
{ for i in "${!entries[@]}"; do printf '%s\t%s\n' "${entries[$i]}" "$(cat "$logs/$i.secs")"; done
  printf 'total\t%s\n' "$((SECONDS-t0))"; } | python3 scripts/formal_timing.py "$recipe" --jobs "$JOBS"
echo "formal-verify (container): ${#FORMAL_CHECKS[@]} checks + ${#FORMAL_EXPECT_VIOLATION[@]} expected violations + ${#FORMAL_TEETH[@]} teeth passed, $JOBS at a time, in $((SECONDS-t0))s."
