"""Durable research tasks, answered by a caller's interpreter or by `live`, which keeps each
service under its cap. `unset` names the keys a run lacks, for a caller to check before it queues;
the command line is `__main__`'s, and what a run prints is `report`'s."""

import os
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import suppress
from functools import partial
from pathlib import Path
from typing import Any, assert_never
from uuid import uuid4

from openai import OpenAI
from typesafe_sdk import TypeSafeClient

from effective.api import Effect
from effective.budget import MeasuredBudget
from effective.cache import Answerable, Cache, FileStore
from effective.cost import Feature, LLMCall, MeteredInterpreter, has
from effective.domain import AskLLM, CallTool, Judge
from effective.engines.absurd import _adapt_ctx
from effective.engines.sqlite import SqliteApp, TaskSnapshot
from effective.govern import BudgetRefused, Exceeded
from effective.handlers.durable import DurableHandler
from effective.interpreters.cli import ClaudePrint
from effective.interpreters.jev import Jev
from effective.interpreters.web import (
    FETCH_TOOL,
    SEARCH_TOOL,
    BraveSearch,
    HeldSearch,
    SearchProvider,
    TavilySearch,
    fetch,
    lasting,
)
from effective.layers import op_layer
from effective.ops import SUBSTRATE_PARAMS, WorkflowOp
from effective.refusals import Unretryable
from effective.spend import TokenBudget, TokenBudgetExhausted
from effective.telemetry import otlp_jsonl_sink, sidecar_spans, traced
from examples.deep_research import reconciler
from examples.deep_research.report import kept, kept_record, record
from examples.deep_research.research import PICKS, research
from examples.deep_research.settings import Research, task_name

SEARCH_KEYS: dict[SearchProvider, str] = {
    "brave": "BRAVE_SEARCH_API_KEY",
    "tavily": "TAVILY_API_KEY",
}
"""The environment variable that holds each search provider's key."""
LLM_TOKENS = 1_000_000
JEV_TOKENS = 200_000
JUDGE_TOKENS = 500
"""Tokens held on Jev's cap while a judgment runs, since a step's judgments run at once. 250
judgments took 358 input tokens at the median and 407 at most, in the `jev-spend` ledgers of
`.deep_research/frameworks-tavily` (2026-11-17) and `.deep_research/crawl-langgraph`
(2026-11-18). Those were written before Jev reserved, one line per judgment; a ledger written
since holds each judgment's estimate and its correction."""
READ_TOKENS = 8_000
"""Tokens held on the reading cap while a page is read, since a step reads its pages at once. On
2026-11-18 a two-step crawl of LangGraph read 78 pages with Haiku for 526k tokens, about 6.7k
each, summed from the usage on its `llm:read` spans in `DIR/spans.jsonl`."""
SPANS = "spans.jsonl"
"""The span file, in a run's directory, that every run with a session writes its spans to."""


@op_layer
def capped(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
    """`op`, refused as the dollar budget refuses it when a service's cap refuses it, so the
    research stops there as it does at its budget. The request the cap refuses is not sent.
    The cap is kept outside the task's checkpoints, so a task runs in one attempt (`Retried`)."""
    try:
        return (yield op)
    except TokenBudgetExhausted as spent:
        raise BudgetRefused(op, Exceeded(spent.spent, spent.limit), str(spent)) from spent


def budget_of(refusal: BudgetRefused) -> str:
    """The budget that made `refusal`: a service's cap, as its refusal says, or the dollar
    `budget`."""
    match refusal.__cause__:
        case TokenBudgetExhausted() as spent:
            return str(spent)
        case _:
            return "budget"


RUN = "run"
"""The param that names a task's run: the id its spans carry and its record is kept
under. A task queued without one is named by its task id."""


def investigate(
    store: Path,
    asked: Research,
    answer_for: Callable[[Research, str], MeteredInterpreter],
    run_id: str | None = None,
) -> dict[str, Any]:
    """Run the research `asked` as one durable task in `store`, in one attempt, and return its
    report. The task keeps `asked` as its params, with `run_id` as its run, and whichever process
    runs it reads its settings and its run from there and is answered by `answer_for` them. It is
    queued under `task_name`, so the process runs no task asking for other answering settings.

    Every task the process runs keeps its record in the store's directory when it ends, completed
    or failed (`report.record`), from the spans its run wrote there; a task whose params do not
    validate keeps none, having no settings to record. A write that fails leaves the outcome as
    it was, and for its own run, completed or failed, the process tries the write once more.

    The measured budget holds each of a step's leads to an equal share of what the run had left of
    `asked.budget` when the step began, each of a lead's reads to an equal share of the lead's,
    and each of a read's judgments to a share of the read's, so a step spends at most what was
    left plus one call per read and judgment. A judgment refused leaves its claim unjudged; if
    acting brought the cost to the budget, the scores after it are refused. The report then holds
    the evidence of the steps before the refusal, and that step's reads when only its scores or
    judgments were refused, and says it stopped for the budget. A service's cap that runs out
    refuses its call the same way (`capped`)."""
    name = task_name(asked)
    root = store.parent

    def task(params: dict[str, Any], ctx: Any) -> Any:
        run = params.get(RUN) or str(ctx.task_id)
        given = Research.model_validate(
            {k: v for k, v in params.items() if k not in SUBSTRATE_PARAMS | {RUN}}
        )
        return governed(
            ctx,
            root,
            run,
            given.budget,
            lambda: answer_for(given, run),
            lambda: research(
                given.question,
                given.cells,
                steps=given.steps,
                pick=PICKS[given.pick],
                second_source=given.second_source,
                until_settled=given.until_settled,
                reconcile=given.reconcile is not None,
            ),
            partial(researched_record, run, given),
        )

    run_id = run_id or str(uuid4())
    return awaited(
        store, name, task, asked.model_dump(), run_id, partial(researched_record, run_id, asked)
    )


def researched_record(
    run: str, asked: Research, ended: dict[str, Any] | str, spans: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """The record of the research run `run`, which asked `asked`."""
    return record(run, task_name(asked), asked.model_dump(mode="json"), ended, spans)


type Recording = Callable[[dict[str, Any] | str, Sequence[dict[str, Any]]], dict[str, Any]]
"""A run's record from how it ended, its report or why it failed, and its spans."""


def governed(
    ctx: Any,
    root: Path,
    run: str,
    budget: float,
    answer: Callable[[], MeteredInterpreter],
    workflow: Callable[[], Effect[dict[str, Any]]],
    recording: Recording,
) -> dict[str, Any]:
    """`workflow`'s report as the task `run`, answered by `answer()` under a dollar budget of
    `budget` and the services' caps (`capped`), keeping in `root` the record `recording` makes
    when it ends, completed or failed. The task runs in its first attempt only, whatever it was
    queued with (`Retried`), and an attempt after it keeps the first's record. A task queued
    before branch shares asks nothing (`QueuedBeforeShares`). A report that
    stopped for the budget names the budget whose refusal stopped it (`refused`)."""
    adapted = _adapt_ctx(ctx)
    if (attempt := adapted.attempt.number) > 1:
        raise Retried(attempt)
    refusals: list[BudgetRefused] = []

    @op_layer
    def noted(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        try:
            return (yield op)
        except BudgetRefused as refusal:
            refusals.append(refusal)
            raise

    try:
        if not has(Feature.from_params(adapted.recorded_params()), Feature.BUDGET_SHARES):
            raise QueuedBeforeShares()
        measured = MeasuredBudget(run_id=run, overall=budget, on_exhaust="fail")
        ran = DurableHandler(adapted, answer(), op_layers=[noted, capped], budget=measured).run(
            workflow
        )
        stopping = refusals[-1:] if ran["stopped"] == "budget" else []
        report = {**ran, "refused": next(map(budget_of, stopping), None)}
    except Exception as failed:
        unless_unwritable(root, recording(reason(failed), spans_of(root, run)))
        raise
    unless_unwritable(root, recording(report, spans_of(root, run)))
    return report


def awaited(
    store: Path,
    name: str,
    task: Callable[[dict[str, Any], Any], Any],
    params: dict[str, Any],
    run_id: str,
    recording: Recording,
) -> dict[str, Any]:
    """Register `task` as `name` in `store`, queue `params` as the run `run_id`, in one attempt,
    run the store's tasks of that name until it ends, and return its report. When its task left
    no record that reads back, or one that disagrees with the store on whether it failed, keep
    the one `recording` makes from what this process saw: a worker can stop after the task keeps
    its record and before the store commits the task."""
    app = SqliteApp(str(store))
    root = store.parent
    try:
        app.register_task(name)(task)
        spawned = app.spawn(name, {**params, RUN: run_id}, idempotency_key=run_id, max_attempts=1)
        match app.run_until_result(spawned):
            case TaskSnapshot(state="completed", result=report):
                once_more(root, run_id, partial(recording, report), failed=False)
                return report
            case TaskSnapshot(state="failed" | "cancelled") as ended:
                failed = Incomplete(ended)
                once_more(root, run_id, partial(recording, str(failed)), failed=True)
                raise failed
            case other:
                # Not ended: another worker may hold it still, so its record stays its own.
                raise Incomplete(other)
    finally:
        app.close()


def once_more(
    root: Path,
    run_id: str,
    recording: Callable[[Sequence[dict[str, Any]]], dict[str, Any]],
    *,
    failed: bool,
) -> None:
    """Keep the run `run_id`'s record, as `recording` makes it from its spans, unless its task
    left one that reads back, says how the run stopped, and says, as the store does, whether it
    `failed`."""
    try:
        stopped = kept_record(root, run_id).get("stopped")
        if stopped is not None and (stopped == "failed") == failed:
            return
    except OSError, ValueError:
        pass
    unless_unwritable(root, recording(spans_of(root, run_id)))


def unless_unwritable(root: Path, run: dict[str, Any]) -> None:
    """Keep `run`'s record in `root` unless the write fails, so a run's outcome does not depend
    on its record: the command that ran it tries once more, and says when it kept none."""
    with suppress(OSError):
        kept(root, run)


def reason(failed: BaseException) -> str:
    """Why `failed` was raised: each message of the exceptions it groups, at any depth, once."""
    return "; ".join(dict.fromkeys(_messages(failed)))


def _messages(failed: BaseException) -> Iterator[str]:
    if isinstance(failed, BaseExceptionGroup):
        for cause in failed.exceptions:
            yield from _messages(cause)
    else:
        yield str(failed)


class Retried(Unretryable):
    """A research task's attempt after its first. A service's cap keeps no checkpoint, so a later
    attempt would ask it again and could find room where the first was refused."""

    def __init__(self, attempt: int) -> None:
        super().__init__(attempt)
        self.attempt = attempt

    def __str__(self) -> str:
        return f"a research task runs in one attempt, and this is attempt {self.attempt}"


class QueuedBeforeShares(Unretryable):
    """A research task queued by a release before branch shares (`cost.Feature.BUDGET_SHARES`).
    That release held its gathers to the budget with a gate this release does not have, so the
    task would run its gathers past its budget."""

    def __init__(self) -> None:
        super().__init__("this research task was queued before branch shares; queue it again")


class Incomplete(RuntimeError):
    """A research task that ended other than completed: `snapshot` says how."""

    def __init__(self, snapshot: TaskSnapshot | None) -> None:
        super().__init__(snapshot)
        self.snapshot = snapshot

    def __str__(self) -> str:
        return f"the research did not complete: {self.snapshot!r}"


def unset(asked: Research) -> list[str]:
    """The environment variables `asked` needs that are not set: Jev's key, the search API's
    unless its searches are kept ones, and OpenAI's when it reconciles."""
    needed = ["JEV_API_KEY"]
    if not asked.held:
        needed.append(SEARCH_KEYS[asked.search])
    if asked.reconcile is not None:
        needed.append("OPENAI_API_KEY")
    return [variable for variable in needed if not os.environ.get(variable)]


def _key(variable: str) -> str:
    if not (value := os.environ.get(variable)):
        raise Unset(variable)
    return value


def live(root: Path, asked: Research, session: str | None = None) -> MeteredInterpreter:
    """The run `asked` answered for real: its search API or its kept searches, the fetcher,
    `claude -p` and Jev, each under its cap in `root`, with every read, judgment and page answered
    once by its content. With `asked.reconcile`, that OpenAI model answers the reconciler route.
    With a `session`, each op's span goes to `root/spans.jsonl` under it."""
    model, reconciling = asked.model, asked.reconcile
    if session is not None:
        (root / SPANS).touch()
    searcher = held_or_paid(root, asked.held, asked.searches, asked.search)
    jev_key = _key("JEV_API_KEY")
    tools = {SEARCH_TOOL: searcher, FETCH_TOOL: fetch}

    def tool(op: CallTool[Any]) -> Any:
        return tools[op.name](op)

    jev = Jev(
        TypeSafeClient(api_key=jev_key),
        TokenBudget(root / "jev-spend", JEV_TOKENS),
        estimate=JUDGE_TOKENS,
    )
    answered: dict[Answerable, str] = {AskLLM: model, Judge: jev.model, FETCH_TOOL: "httpx"}
    models: dict[str, LLMCall] = {}
    if reconciling is not None:
        models = reconciler.reconciler(root, reconciling, OpenAI(api_key=_key("OPENAI_API_KEY")))
        answered |= reconciler.answered(reconciling)
    return MeteredInterpreter(
        llm=ClaudePrint(model, TokenBudget(root / "llm-spend", LLM_TOKENS), estimate=READ_TOKENS),
        tools=tool,
        judge=jev,
        models=models,
        cache=Cache(FileStore(root / "ops"), answered, keeps=lasting),
        domain_layers=[]
        if session is None
        else [traced(otlp_jsonl_sink(root / SPANS), session_id=session)],
    )


def spans_of(root: Path, session: str) -> list[dict[str, Any]]:
    """The spans the run `session` wrote to `root`'s span file, or none when it has none."""
    return sidecar_spans(spans, session_id=session) if (spans := root / SPANS).exists() else []


class Unset(LookupError):
    """A key the run needs is not in the environment."""

    def __init__(self, variable: str) -> None:
        super().__init__(variable)
        self.variable = variable

    def __str__(self) -> str:
        return f"{self.variable} is not set"


def held_or_paid(
    root: Path, held: bool, searches: int, search: SearchProvider
) -> HeldSearch | BraveSearch | TavilySearch:
    """The `search` tool: the kept responses from `search` when `held`, or else its API under a
    cap of `searches` requests in `root`."""
    if held:
        return HeldSearch(root / "search", provider=search)
    variable = SEARCH_KEYS[search]
    key = _key(variable)
    kept = root / "search"
    match search:
        case "brave":
            return BraveSearch(key, TokenBudget(root / "brave-requests", searches), kept)
        case "tavily":
            return TavilySearch(key, TokenBudget(root / "tavily-credits", searches), kept)
        case unreachable:
            assert_never(unreachable)
