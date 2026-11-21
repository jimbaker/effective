"""The command that reconciles a research report's claims with a second model, OpenAI's, and
prints each cell's settled value. What reconciling does and why is in this example's README.

    deep-research reconcile "LangGraph" license="..." durable="..." \\
        --report REPORT.json --dir DIR [--model gpt-6-luna] [--rounds 3] [--out OUT.json]

The model reads `OPENAI_API_KEY`. Its answers are kept in `DIR/ops` under the model's name, so a
rerun asks only what is new; its caller, prices and cap are `reconciler.py`'s. A reconciling run
is governed as a research run is (`runner.governed`): `--budget`, $1.00 by default, is its
budget, a cap that runs out stops it as the budget does, and its spans and record are kept in
`DIR` under its own id.
"""

import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path
from typing import Any, NotRequired, TypedDict
from uuid import uuid4

from openai import OpenAI
from pydantic import BaseModel, ConfigDict, TypeAdapter, with_config

from effective import config as cfg
from effective.cache import Cache, FileStore
from effective.command import Refusal, Report, run
from effective.cost import MeteredInterpreter, Usage
from effective.domain import AskLLM, CallTool
from effective.markdown import Markdown, markdown, table
from effective.ops import SUBSTRATE_PARAMS
from effective.telemetry import otlp_jsonl_sink, traced
from examples.deep_research.reconciler import MODEL, answered, reconciler
from examples.deep_research.reconciliation import ROUNDS, Reconciled, reconcile
from examples.deep_research.report import record, recorded
from examples.deep_research.runner import RUN, SPANS, awaited, governed
from examples.deep_research.settings import BUDGET, Budget, Cells, Reconciler, questioned


def _no_tools(op: CallTool[Any]) -> Any:
    raise LookupError(op.name)


def _unrouted(op: AskLLM[Any]) -> tuple[Any, Usage]:
    raise LookupError("reconciling asks only on the reconciler route")


def interpreter(
    root: Path, model: str, client: Any, session: str | None = None
) -> MeteredInterpreter:
    """The reconciling model under its cap in `root`, its answers kept in `root/ops` by content
    under the model's name. With a `session`, each op's span goes to `root`'s span file under
    it."""
    if session is not None:
        (root / SPANS).touch()
    return MeteredInterpreter(
        llm=_unrouted,
        tools=_no_tools,
        models=reconciler(root, model, client),
        cache=Cache(FileStore(root / "ops"), answered(model)),
        domain_layers=[]
        if session is None
        else [traced(otlp_jsonl_sink(root / SPANS), session_id=session)],
    )


@with_config(ConfigDict(extra="forbid"))
class Asked(TypedDict):
    """What one reconciling task is asked, kept with the task: whichever process runs it reads
    its claims and its model from here, never from the process that queued it. A key it does not
    declare is refused, so a task queued under another shape fails rather than running on a
    setting it lost."""

    question: str
    cells: dict[str, str]
    claims: list[dict[str, Any]]
    rounds: int
    model: str
    dir: str
    budget: NotRequired[Budget]
    """The run's budget in dollars, `BUDGET` for a task queued without one."""


ASKED = TypeAdapter(Asked)
STOPS: dict[Reconciled, str] = {
    "judged": "Stopped: every claim on its page is judged and every cell grouped.",
    "budget": "Stopped: the dollar budget or a service's cap refused a request.",
}
"""What a reconciled report says of why its run stopped."""


def reconciled_record(
    run: str, asked: Asked, ended: dict[str, Any] | str, spans: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """The record of the reconciling run `run`, which asked `asked`: its settings are what it was
    asked but its claims, which are its input, counted."""
    settings = {k: v for k, v in asked.items() if k != "claims"}
    settings |= {"claims": len(asked["claims"]), "budget": asked.get("budget", BUDGET)}
    return record(run, "reconcile", settings, ended, spans)


def reconciled(
    store: Path,
    asked: Asked,
    answer_for: Callable[[Asked, str], MeteredInterpreter],
    run_id: str | None = None,
) -> dict[str, Any]:
    """Reconcile as one durable task in `store`, in one attempt, as the run `run_id`, and return
    its report. Each task the store runs is answered by `answer_for` its own `Asked` and run, and
    keeps its record in the store's directory (`runner.governed`)."""
    root = store.parent

    def task(params: dict[str, Any], ctx: Any) -> Any:
        run = params.get(RUN) or str(ctx.task_id)
        given = ASKED.validate_python(
            {k: v for k, v in params.items() if k not in SUBSTRATE_PARAMS | {RUN}}
        )
        return governed(
            ctx,
            root,
            run,
            given.get("budget", BUDGET),
            lambda: answer_for(given, run),
            lambda: reconcile(given["question"], given["cells"], given["claims"], given["rounds"]),
            partial(reconciled_record, run, given),
        )

    run_id = run_id or str(uuid4())
    recording = partial(reconciled_record, run_id, asked)
    return awaited(store, "reconcile", task, dict(asked), run_id, recording)


def table_of(report: Mapping[str, Any]) -> Markdown:
    rows = [
        [
            cell,
            found["value"] if found else "unsettled",
            "yes" if report["converged"][cell] else "no",
        ]
        for cell, found in report["cells"].items()
    ]
    return table(["cell", "value", "grouping converged"], rows)


RECONCILING = cfg.union(
    cfg.declare("question", cfg.STR),
    cfg.declare("report", cfg.STR),
    cfg.given("dir", ".deep_research"),
    cfg.given("model", MODEL),
    cfg.given("rounds", ROUNDS),
    cfg.given("out", None, cfg.optional(cfg.STR)),
    cfg.given("budget", BUDGET),
)
"""The reconcile command's settings but its cells, which the command line binds."""


class Reconciling(BaseModel):
    """Reconcile a research report's claims with a second model, OpenAI's, and settle each cell."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    question: str
    """What the report researched."""
    cells: Cells
    """The cells to settle, each `name="what it asks"`."""
    report: str
    """The research report, as `run --format json` writes it."""
    dir: str
    """The directory that keeps the judgments, the token cap, spans and records."""
    model: Reconciler
    """The OpenAI model that judges, with `OPENAI_API_KEY`."""
    rounds: int
    """Grouping rounds per cell before it reports the grouping as it stands."""
    out: str | None
    """Where to write the whole reconciled report as JSON."""
    budget: Budget
    """The run's budget: dollars its judgments may report before the next is refused."""


def reconciling(asked: Reconciling) -> Report | Refusal:
    """Reconcile the report's claims, print each cell's settled value, and with `out` write the
    whole reconciled report, every claim with its judgment, as JSON."""
    if "OPENAI_API_KEY" not in os.environ:
        return Refusal(t"{'OPENAI_API_KEY':code} is not set")
    root = Path(asked.dir)
    root.mkdir(parents=True, exist_ok=True)
    client = OpenAI()
    task = Asked(
        question=asked.question,
        cells=asked.cells,
        claims=json.loads(Path(asked.report).read_text())["claims"],
        rounds=asked.rounds,
        model=asked.model,
        dir=asked.dir,
        budget=asked.budget,
    )
    run_id = str(uuid4())
    report = reconciled(
        root / "reconcile.db",
        task,
        lambda given, run: interpreter(Path(given["dir"]), given["model"], client, session=run),
        run_id,
    )
    if asked.out is not None:
        Path(asked.out).write_text(json.dumps(report, indent=2))
    stopped = STOPS[report["stopped"]]
    return Report(markdown(t"{table_of(report)}\n\n{stopped}\n\n{recorded(root, run_id)}"))


command = questioned(
    RECONCILING,
    Reconciling,
    reconciling,
    name="deep-research reconcile",
    required="--report REPORT.json",
)
"""The command `reconcile QUESTION CELL... --report REPORT.json [FLAG...]`."""


def main(argv: Sequence[str] | None = None) -> int:
    return run(command, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
