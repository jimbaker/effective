#!/usr/bin/env bash
# Install the pinned formal toolchain (infra/formal/PIN.txt) on this machine.
# Idempotent. Never installs anything globally: quint lands in
# infra/formal/node_modules via `npm ci --ignore-scripts` (lockfile-integrity
# enforced), and apalache is fetched with curl into ~/.quint, its jar
# hash-verified against the PIN before anything runs it.
set -eo pipefail
cd "$(dirname "$0")/.."
PIN=infra/formal/PIN.txt

# --- prerequisites we do NOT install: node/npm and a Java runtime ------------
if ! command -v npm >/dev/null 2>&1; then
    echo "formal-setup: npm not found on PATH." >&2
    echo "  nvm machines: 'source ~/.nvm/nvm.sh' first." >&2
    exit 1
fi
JAVA_MAJOR=$(java -version 2>&1 | head -1 | sed -E 's/.*"([0-9]+)[.".].*/\1/')
if [ -z "$JAVA_MAJOR" ] || [ "$JAVA_MAJOR" -lt 21 ]; then
    echo "formal-setup: Apalache needs a Java runtime >= 21 (found: ${JAVA_MAJOR:-none})." >&2
    exit 1
fi

# --- quint, pinned via lockfile integrity ----------------------------------
echo "==> quint $(awk '$1=="quint"{print $2}' $PIN) via npm ci (lockfile sha512, scripts disabled)"
(cd infra/formal && npm ci --ignore-scripts --no-audit --no-fund)
QUINT="$PWD/infra/formal/node_modules/.bin/quint"
"$QUINT" --version

# --- apalache: fetch the pinned dist where quint looks, and check the jar hash before anything
# runs it (the Containerfile fetches the same artifact the same way). The dist is unpacked in a
# staging directory and moved into place whole, so an interrupted fetch leaves no dist behind.
APALACHE=$(awk '$1=="apalache"{print $2}' $PIN)
EXPECT=$(awk '$1=="apalache.jar.sha256"{print $2}' $PIN)
DIST="$HOME/.quint/apalache-dist-$APALACHE"
JAR=apalache/lib/apalache.jar
LAUNCHER=apalache/bin/apalache-mc

refuse() {
    echo "formal-setup: $1 — refusing to trust it." >&2
    echo "  expected jar sha256 $EXPECT (infra/formal/PIN.txt)" >&2
    echo "  If you bumped quint/apalache deliberately, re-record the hash from" >&2
    echo "  two independent machines per the PIN.txt procedure." >&2
    exit 1
}

if [ ! -e "$DIST" ]; then
    echo "==> fetching apalache $APALACHE"
    mkdir -p "$HOME/.quint"
    stage=$(mktemp -d "$HOME/.quint/.apalache-dist-$APALACHE.XXXXXX")
    trap 'rm -rf "$stage"' EXIT
    curl -fsSL "https://github.com/apalache-mc/apalache/releases/download/v${APALACHE}/apalache.tgz" \
        | tar -xz -C "$stage"
    [ -x "$stage/$LAUNCHER" ] || refuse "the fetched apalache $APALACHE has no launcher"
    ACTUAL=$(sha256sum "$stage/$JAR" | cut -d' ' -f1)
    [ "$EXPECT" = "$ACTUAL" ] || refuse "the fetched apalache.jar sha256 is $ACTUAL"
    mv "$stage" "$DIST"
    trap - EXIT
fi
[ -f "$DIST/$JAR" ] && [ -x "$DIST/$LAUNCHER" ] \
    || refuse "$DIST is incomplete (remove it and rerun just formal-setup)"
ACTUAL=$(sha256sum "$DIST/$JAR" | cut -d' ' -f1)
[ "$EXPECT" = "$ACTUAL" ] || refuse "$DIST/$JAR sha256 is $ACTUAL (remove the dist and rerun)"
echo "==> apalache $APALACHE jar hash OK ($ACTUAL)"

# --- lean: pinned elsewhere (formal/lean/lean-toolchain via elan) -----------
if [ -x "$HOME/.elan/bin/lake" ] || command -v lake >/dev/null 2>&1; then
    # In formal/lean, elan runs the Lean its lean-toolchain pins; elsewhere, it may download the newest.
    echo "==> lean: lake present ($(cd formal/lean && PATH="$HOME/.elan/bin:$PATH" lake --version | head -1))"
else
    echo "==> lean: elan/lake not found — install elan to run 'just formal' Lean half" >&2
fi
echo "formal-setup: done. Fast gate: 'just formal'; full checks: 'just formal-verify'."
