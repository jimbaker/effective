#!/usr/bin/env bash
# The slow formal gate, BARE-METAL fallback for devices without Podman. Runs exactly the
# checks in scripts/formal_checks.sh — the same list the sandboxed default
# (formal_verify_container.sh) runs — preceded by the apalache jar hash check so a tampered
# or drifted dist refuses to run.
#
# Prefer `just formal-verify` (sandboxed: --network=none, read-only spec mount, tmpfs
# workdir). This path executes the npm dependency graph and the JVM against your real
# filesystem with network access; it exists for devices that cannot run Podman.
set -eo pipefail
cd "$(dirname "$0")/.."
PIN=infra/formal/PIN.txt
QUINT="$PWD/infra/formal/node_modules/.bin/quint"
[ -x "$QUINT" ] || { echo "formal-verify: no pinned quint — run 'just formal-setup' first." >&2; exit 1; }

bash scripts/formal_apalache_check.sh formal-verify

# FORMAL_REGISTRY names another list, as a run of some of the entries does.
# shellcheck source=scripts/formal_checks.sh
source "${FORMAL_REGISTRY:-scripts/formal_checks.sh}"
cd formal/quint

# A check that must pass. quint exits 0 on an observation it looked for and missed, so a run with
# `--search-observations` must also list each one reached (`all_observed`, in the registry).
run_check() {
    echo "==> $*"
    local t0=$SECONDS out rc=0
    out=$("$QUINT" "$@" 2>&1) || rc=$?
    echo "$out"
    (( rc == 0 )) || exit "$rc"
    if [[ " $* " == *" --search-observations "* ]] && ! all_observed "$out"; then
        echo "    OBSERVATIONS FAILED: quint reached no observation, or missed one" >&2
        exit 1
    fi
    echo "    (done in $((SECONDS-t0))s)"
}

# A check that must FAIL with a counterexample. A zero exit means the counterexample vanished,
# and a non-zero exit without one means quint never checked the property.
run_expect_violation() {
    local file="$1" args="$2" what="$3"
    echo "==> [expect violation] $file $args — $what"
    local out
    # shellcheck disable=SC2086
    if out=$("$QUINT" verify "$file" $args 2>&1); then
        echo "    GUARD FAILED: $what, but the check PASSED" >&2
        return 1
    fi
    if ! grep -qF "$FORMAL_COUNTEREXAMPLE" <<< "$out"; then
        echo "    GUARD FAILED: $what, but quint found no counterexample:" >&2
        tail -3 <<< "$out" >&2
        return 1
    fi
    echo "    violated, as it must"
}

# A tooth: copy the model, flip its design toggle to the known-buggy value, assert the
# checker still finds the counterexample.
run_tooth() {
    local file="$1" from="$2" to="$3" args="$4" what="$5"
    echo "==> [tooth] $file: $from -> $to — $what"
    local dir
    dir=$(mktemp -d)
    sed "s/$from/$to/" "$file" > "$dir/bug_$file"
    cp common.qnt "$dir/"  # the module the models import
    local out
    # shellcheck disable=SC2086
    if out=$(cd "$dir" && "$QUINT" verify "bug_$file" $args 2>&1); then
        echo "    TOOTH FAILED: $what, but the check PASSED" >&2
        rm -rf "$dir"
        return 1
    fi
    rm -rf "$dir"
    if ! grep -qF "$FORMAL_COUNTEREXAMPLE" <<< "$out"; then
        echo "    TOOTH FAILED: $what, but quint found no counterexample:" >&2
        tail -3 <<< "$out" >&2
        return 1
    fi
    echo "    broke, as it must"
}

# Each entry's time goes to the timing log (scripts/formal_timing.py), the entry as the container
# gate names it, so the two logs compare entry by entry.
times=$(mktemp)
trap 'rm -f "$times"' EXIT
t0=$SECONDS
timed() {
    local label=$1 start=$SECONDS
    shift
    "$@"
    printf '%s\t%s\n' "$label" "$((SECONDS-start))" >> "$times"
}
for c in "${FORMAL_CHECKS[@]}"; do
    # shellcheck disable=SC2086
    timed "check|$c" run_check $c
done
for v in "${FORMAL_EXPECT_VIOLATION[@]}"; do
    IFS='|' read -r file args what <<< "$v"
    timed "violation|$v" run_expect_violation "$file" "$args" "$what"
done
for t in "${FORMAL_TEETH[@]}"; do
    IFS='|' read -r file from to args what <<< "$t"
    timed "tooth|$t" run_tooth "$file" "$from" "$to" "$args" "$what"
done
recipe=formal-verify-host
[[ -z $FORMAL_REGISTRY ]] || recipe="formal-verify-host:$(basename "$FORMAL_REGISTRY" .sh)"
{ cat "$times"; printf 'total\t%s\n' "$((SECONDS-t0))"; } \
    | (cd ../.. && python3 scripts/formal_timing.py "$recipe" --jobs 1)
echo "formal-verify (host): ${#FORMAL_CHECKS[@]} checks + ${#FORMAL_EXPECT_VIOLATION[@]} expected violations + ${#FORMAL_TEETH[@]} teeth passed in $((SECONDS-t0))s."
