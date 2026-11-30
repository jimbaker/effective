#!/usr/bin/env bash
# Refuse unless the installed Apalache is the pinned one: the dist `just formal-setup` installs,
# its jar's sha256 the one infra/formal/PIN.txt records. A host run of quint's `verify` with the
# Apalache backend comes after this check, since quint fetches a missing dist itself, unchecked.
#
#   bash scripts/formal_apalache_check.sh NAME   # NAME prefixes the refusal
set -eo pipefail
cd "$(dirname "$0")/.."
NAME=${1:-formal}
PIN=infra/formal/PIN.txt
APALACHE=$(awk '$1=="apalache"{print $2}' $PIN)
JAR="$HOME/.quint/apalache-dist-$APALACHE/apalache/lib/apalache.jar"
[ -f "$JAR" ] || { echo "$NAME: apalache dist missing; run 'just formal-setup' first." >&2; exit 1; }
EXPECT=$(awk '$1=="apalache.jar.sha256"{print $2}' $PIN)
ACTUAL=$(sha256sum "$JAR" | cut -d' ' -f1)
if [ "$EXPECT" != "$ACTUAL" ]; then
    echo "$NAME: apalache.jar sha256 MISMATCH (expected $EXPECT, got $ACTUAL); refusing." >&2
    exit 1
fi
