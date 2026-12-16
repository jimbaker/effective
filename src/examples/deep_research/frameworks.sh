#!/usr/bin/env bash
# Compare five durable-workflow frameworks on the open web: each a run, asked the same four facts
# in the words a person types on the Ask page. It searches, reads, and judges, so it spends, and
# a run starts only with the keys the deployment names. Serve the comparison under the same
# deployment, as the README shows, to read it on the pages.
set -euo pipefail
here="$(dirname "${BASH_SOURCE[0]}")"
export RESEARCH_CONFIG="$here/deploy/local.yaml:$here/deploy/frameworks.yaml"
store=.deep_research/runs.db

mkdir -p .deep_research
deep-research question request LangGraph PydanticAI Temporal DBOS Inngest \
    --fact license="License" \
    --fact maintainer="Maintainer" \
    --fact storage="Storage" \
    --fact languages="Languages it has SDKs in" \
    > .deep_research/frameworks.jsonl
deep-research run start - --store "$store" < .deep_research/frameworks.jsonl
deep-research worker start --store "$store" --until-empty
deep-research question compare --store "$store" --wide
