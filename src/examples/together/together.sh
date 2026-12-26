#!/usr/bin/env bash
# Start a case in the agent firm and answer a question in Kestrel, a fictional web, then serve both
# behind one login. It needs no key and makes no paid call: the costs Kestrel reports are simulated.
# Its stores are files in the directory it is run from.
set -euo pipefail
examples="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export FIRM_CONFIG="$examples/agentfirm/deploy/local.yaml"
export RESEARCH_CONFIG="$examples/deep_research/deploy/kestrel.yaml"

# The run waits on a $12,000 credit, which the controller decides.
firm case request sla-cap --store firm.db | firm run start - --store firm.db
firm worker start --store firm.db --until-empty

deep-research research "Kestrel probe" \
    launch="the year the Kestrel probe launched" \
    operator="the agency that operates the Kestrel probe"

python -m examples.together serve --firm firm.db "$@"
