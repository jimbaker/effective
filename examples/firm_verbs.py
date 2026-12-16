"""The firm's `invoice overdue`, declared once and answered on every surface that mounts it.

    uv run python examples/firm_verbs.py

It works Bob's case as `src/examples/agentfirm/resolve.sh` does, offline, under the firm's own
deployment, then asks for the invoices past due on the command line and over HTTP, and prints
two sections, which `src/examples/agentfirm/README.md` copies between
`<!-- output: examples/firm_verbs.py#NAME -->` markers:

| section | what it shows                                                  |
|---------|----------------------------------------------------------------|
| `cli`   | `firm invoice overdue --days 30 --format md`                   |
| `http`  | `GET /invoice/overdue?days=30` from the firm's server, as JSON |

The verb reads the day from `invoices.today`; the example reads the books on 2026-11-15, so what
it prints holds on any day it runs.
"""

import contextlib
import io
import json
import tempfile
from contextlib import chdir
from datetime import date
from unittest import mock

from fastapi.testclient import TestClient

from effective import operating
from effective.serving import server
from examples.agentfirm import invoices
from examples.agentfirm.deployment import deployment, deployment_config, production
from examples.agentfirm.operate import FIRM, main, requested

STORE = "firm.db"
HERE = "http://testserver"
LOCAL: dict[str, str] = {}
"""An environment naming no `FIRM_CONFIG`, so the example runs under `deploy/local.yaml`."""
ON = date(2026, 11, 15)
"""The day the books are read on."""


def section(name: str) -> None:
    print(f"== {name} ==")


def worked() -> None:
    """Bob's case requested, its credit approved, and worked until the write-off waits."""
    operating.start_runs(
        STORE, production, [requested(STORE, "sla-cap", deployment_config(LOCAL))]
    )
    operating.work(STORE, production, until_empty=True)
    operating.decide(STORE, operating.approvals(STORE), "approve", by="controller")
    operating.work(STORE, production, until_empty=True)


def main_() -> None:
    with (
        tempfile.TemporaryDirectory() as directory,
        chdir(directory),
        mock.patch.object(invoices, "today", return_value=ON),
    ):
        worked()
        section("cli")
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            main(["invoice", "overdue", "--days", "30", "--store", STORE, "--format", "md"])
        print(said.getvalue().rstrip("\n"))

        section("http")
        app = server(STORE, production, deployment(LOCAL).operating, origin=HERE, system=FIRM)
        with TestClient(app) as client:
            client.post("/signin", data={"name": "auditor"}, headers={"origin": HERE})
            answered = client.get("/invoice/overdue", params={"days": 30})
        print(json.dumps(answered.json(), indent=2))


if __name__ == "__main__":
    main_()
