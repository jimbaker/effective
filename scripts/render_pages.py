"""Render the examples' served pages for the READMEs: start Bob's case in a temporary directory,
work it to its approval, and save the pages a person reads at each point as self-contained HTML,
with the run in the firm's phases as SVG. Then research the fictional Kestrel probe offline, and
save one question's page and the comparison of two. Last, take an order of supplies through
`examples/operated_workflow.py`, and save its story.

    uv run python scripts/render_pages.py OUT

writes `OUT/site/*.html`, to screenshot in a browser in light and dark, and `OUT/run-graph.svg`.
The pages carry their styles inline, so each file renders alone. The server draws a run's graph as
`firm serve` does, by the pinned elkjs under Podman.
"""

import os
import runpy
import sys
import tempfile
from pathlib import Path

import httpx2
from fastapi.testclient import TestClient
from pydantic import BaseModel

from effective import config as cfg
from effective import operating
from effective.cli import command
from effective.command import Refusal, Said
from effective.command import run as run_command
from effective.graph.layout import elkjs, prepare, to_svg
from effective.operating_pages import graph_of
from effective.serving import server
from examples.agentfirm.cases import CASES
from examples.agentfirm.deployment import deployment, deployment_config, production
from examples.agentfirm.operate import FIRM, requested
from examples.agentfirm.operate import main as firm
from examples.deep_research import deployment as research
from examples.deep_research.__main__ import DEEP_RESEARCH
from examples.deep_research.answers import facts_id, question_id
from examples.deep_research.kestrel import FACTS, PROBES
from examples.deep_research.settings import Research, asking

ORIGIN = "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parent.parent


class Rendering(BaseModel):
    out: str
    """The directory the pages and the graph are written to."""


def signed_in(app, name: str) -> TestClient:
    """A browser on `app` signed in as `name` through the local chooser."""
    client = TestClient(app, base_url=ORIGIN)
    client.post("/login", data={"name": name}, headers={"origin": ORIGIN}).raise_for_status()
    return client


def saved(client: TestClient, path: str, out: Path) -> None:
    """The page at `path`, written to `out`."""
    answered = client.get(path)
    answered.raise_for_status()
    out.write_text(answered.text)


def render(chosen: Rendering) -> Said:
    try:
        return rendered(Path(chosen.out).resolve())
    except httpx2.HTTPStatusError as failed:
        route, status = failed.request.url.path, failed.response.status_code
        return Refusal(t"the server answered {route} with {status}")


def rendered(out: Path) -> Said:
    """The pages and the graph, written under `out`."""
    site = out / "site"
    site.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        os.chdir(scratch)  # the firm's deployment names its books and spans by relative paths
        store = str(Path(scratch) / "firm.db")
        working = ["worker", "start", "--store", store, "--until-empty"]
        wanted = requested(store, "sla-cap", deployment_config())
        operating.start_runs(store, production, [wanted])
        if firm(working):
            return Refusal(t"the firm could not work sla-cap")
        settled = deployment()
        app = server(
            store,
            production,
            settled.operating,
            origin=ORIGIN,
            layout=elkjs.layout,
            spans=settled.telemetry.source(),
            system=FIRM,
        )
        saved(signed_in(app, "controller"), "/view/approval/list", site / "approval-list.html")
        saved(signed_in(app, "controller"), "/approvals", site / "firm-approvals.html")
        (asked,) = operating.approvals(store)
        approving = ["approval", "approve", str(asked.task_id), "--store", store]
        if firm([*approving, "--by", "controller"]) or firm(working):
            return Refusal(t"the controller's approval did not finish the run")
        auditor = signed_in(app, "auditor")
        (resolved,) = [run for run in operating.runs(store) if run.workflow == "resolve"]
        asked_for = f"task={resolved.task_id}&view=phases"
        saved(auditor, f"/view/run/graph?{asked_for}", site / "run-graph.html")
        saved(auditor, "/", site / "firm-home.html")
        invoice = CASES["sla-cap"].invoice.id
        saved(auditor, f"/invoices/{invoice}", site / "firm-invoice.html")
        saved(auditor, "/view/run/list", site / "run-list.html")
        saved(auditor, "/view/queue/show", site / "queue-show.html")
        answered = auditor.get(f"/run/graph?{asked_for}")
        answered.raise_for_status()
        graph = graph_of(answered.json()["records"])
        researched(site)
        ordered(site)
    if graph is None:
        return Refusal(t"the run graph's records hold no graph")
    laid = prepare(graph, direction="DOWN")
    drawing = to_svg(laid, elkjs.layout(laid), inline_css=True)
    lines = (line.rstrip() for line in drawing.splitlines())
    (out / "run-graph.svg").write_text("\n".join(lines) + "\n")
    return None


def researched(site: Path) -> None:
    """The page of the Kestrel probe's question, and its comparison with the Merlin probe's, asked
    in Kestrel's fictional web."""
    layers = Path(research.__file__).parent / "deploy" / "kestrel.yaml"
    os.environ[research.CONFIG] = str(layers)
    deployed = research.deployment()
    deployed.root.mkdir(parents=True)
    store = str(deployed.store)
    asked = [cfg.resolve(asking(probe, FACTS), Research) for probe in PROBES]
    requests = [deployed.requested(one) for one in asked]
    operating.start_runs(store, research.production, requests)
    operating.work(store, research.production, until_empty=True)
    app = server(
        store, research.production, deployed.operating, origin=ORIGIN, system=DEEP_RESEARCH
    )
    researcher = signed_in(app, "researcher")
    question, compared = question_id(PROBES[0], FACTS), facts_id(FACTS)
    saved(researcher, f"/questions/{question}", site / "research-question.html")
    saved(researcher, f"/compare/{compared}", site / "research-compare.html")


def ordered(site: Path) -> None:
    """The story of one order of supplies, once its lead has allowed it."""
    system = runpy.run_path(str(ROOT / "examples" / "operated_workflow.py"))
    register, store = system["register"], "orders.db"
    operating.start(store, register, "order", {"run_id": "o-1", "item": "filter", "count": 12})
    operating.work(store, register, until_empty=True)
    operating.decide(store, operating.approvals(store), "approve", by="lead")
    operating.work(store, register, until_empty=True)
    (run,) = operating.runs(store)
    app = server(store, register, system["operators"](), origin=ORIGIN, system=system["SUPPLIES"])
    saved(signed_in(app, "lead"), f"/view/run/story?task={run.task_id}", site / "order-story.html")


if __name__ == "__main__":
    declared = cfg.given("out", "renders", cfg.STR)
    program = command(declared, Rendering, render, name="render-pages", positional=("out",))
    sys.exit(run_command(program, sys.argv[1:]))
