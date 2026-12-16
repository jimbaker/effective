#!/usr/bin/env bash
# The SLA case, from its request to the second decision it waits on. Each line is a process of its
# own, and the run lives in firm.db between them.
set -euo pipefail

firm case request sla-cap --store firm.db | firm run start - --store firm.db
firm worker start --store firm.db --until-empty

# The run waits on a $12,000 credit. The controller approves it, and the run posts it.
firm approval list --store firm.db | firm approval approve - --store firm.db --by controller
firm worker start --store firm.db --until-empty

# The case is resolved, and the $18,000 still owed waits with a collector, who asks to write it off.
firm run list --store firm.db
firm approval list --store firm.db
