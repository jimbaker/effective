#!/usr/bin/env bash
# Research the fictional Kestrel probe, then read the run that did it.
set -euo pipefail
export RESEARCH_CONFIG="$(dirname "${BASH_SOURCE[0]}")/deploy/kestrel.yaml"

deep-research research "Kestrel probe" \
    launch="the year the Kestrel probe launched" \
    operator="the agency that operates the Kestrel probe"

# The run is kept in the deployment's store.
deep-research run list --store .kestrel/runs.db
