"""A research run as a durable task: the request that starts one, the workflow that runs it under
its budget and its services' caps, and the run worked to its end. What answers a run's ops is the
deployment's (`deployment.py`), or a caller's own."""

from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import UUID, uuid4

from pydantic import ConfigDict, model_validator

from effective import config as cfg
from effective import operating
from effective.budget import MeasuredBudget
from effective.config.carried import carried
from effective.cost import MeteredInterpreter, Usage
from effective.domain import CallTool, DomainOp
from effective.engines import TaskSnapshot, TaskState
from effective.engines.absurd import _adapt_ctx
from effective.govern import BudgetRefused, Exceeded
from effective.handlers.durable import DurableHandler
from effective.layers import op_layer
from effective.operating import Registration, RunRequestRecord
from effective.ops import CONFIG_PARAM, SUBSTRATE_PARAMS, Step, WorkflowOp
from effective.refusals import Unretryable
from effective.spend import TokenBudgetExhausted
from examples.deep_research.research import PICKS, research
from examples.deep_research.settings import Reconciler, Research, Settings, asking, chosen
from examples.deep_research.sources import SOURCE_TOOL, DataSource, charged, set_aside

WORKFLOW = "research"
"""The workflow a research run is started as."""

type Answering = Callable[[str], MeteredInterpreter]
"""What answers a run's ops, given the session its spans carry: its task id."""


def _every_setting_required(schema: dict[str, Any]) -> None:
    """`Run`'s schema, which requires each setting its validator does, and gives no field a
    default."""
    for field in schema["properties"].values():
        field.pop("default", None)
    schema["required"] = list(dict.fromkeys([*schema.get("required", []), *Settings.model_fields]))


class SettingsLeftOut(ValueError):
    """A run's params that leave settings out, which a run is not given by default."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(names)
        self.names = names

    def __str__(self) -> str:
        return "the run's params leave out " + ", ".join(self.names)


class Run(Research):
    """A run's params: what it was asked, and the model that judges its claims, or `None` for the
    quote check alone. The model decides which ops the run takes, so the run keeps it. Its params
    name every setting: one left out is refused, rather than given the default of the release
    that reads it, which may not be the one that asked."""

    model_config = ConfigDict(json_schema_extra=_every_setting_required)
    reconcile: Reconciler | None
    sources: tuple[DataSource, ...] = ()
    """The sources it may ask beside the web, which the deployment names. A run asked before there
    were any names none, and asks none."""

    @model_validator(mode="before")
    @classmethod
    def _every_setting(cls, given: Any) -> Any:
        if isinstance(given, Mapping) and (unnamed := set(Settings.model_fields) - given.keys()):
            raise SettingsLeftOut(sorted(unnamed))
        return given


def requested(
    asked: Research,
    reconcile: Reconciler | None = None,
    answered_by: cfg.Config | None = None,
    sources: Sequence[DataSource] = (),
) -> RunRequestRecord:
    """The request to run `asked`, under a key of its own, so a request sent twice starts one run.
    Its params are `asked`, and carry the config it resolves from, with what answers it
    (`effective.config.carried`), so runs asked the same of the same services are one group to
    `run list --config` and `run compare`."""
    settings = asked.model_dump(exclude={"question", "cells"})
    config = cfg.union(
        chosen(asking(asked.question, asked.cells), **settings),
        cfg.given("reconcile", reconcile, cfg.optional(cfg.STR)),
        *([cfg.given("sources", [one.name for one in sources])] if sources else []),
        *([] if answered_by is None else [answered_by]),
    )
    run = Run(**asked.model_dump(), reconcile=reconcile, sources=tuple(sources))
    params = carried(run.model_dump(exclude=None if sources else {"sources"}), config)
    return RunRequestRecord(workflow=WORKFLOW, params=params, key=str(uuid4()))


def asked_of(params: dict[str, Any]) -> Run:
    """What the run started with `params` was asked: those the substrate and its carried config
    add are left out."""
    given = {k: v for k, v in params.items() if k not in SUBSTRATE_PARAMS | {CONFIG_PARAM}}
    return Run.model_validate(given)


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


class OpenedWhenAsked:
    """What answers a run's ops, opened by the first op it is asked. A run read back from its
    record asks none, so its reader needs no key of the services that answered it."""

    def __init__(self, opening: Callable[[], MeteredInterpreter]) -> None:
        self._opening, self._lock = opening, Lock()
        self._opened: MeteredInterpreter | None = None

    def _answers(self) -> MeteredInterpreter:
        with self._lock:  # a step's searches ask at once
            if self._opened is None:
                self._opened = self._opening()
            return self._opened

    def run(self, op: DomainOp[Any]) -> Any:
        return self._answers().run(op)

    def run_metered(self, op: DomainOp[Any]) -> tuple[Any, Usage]:
        return self._answers().run_metered(op)


class AskedElsewhere(Unretryable):
    """A run asked of other services than those that would answer it, whose config would then say
    what did not answer it."""

    def __init__(self, differ: Mapping[str, tuple[Any, Any]]) -> None:
        super().__init__(differ)
        self.differ = dict(differ)

    def __str__(self) -> str:
        each = "; ".join(
            f"{name} was {asked!r} and is {here!r}" for name, (asked, here) in self.differ.items()
        )
        return f"the run was asked of another deployment, so ask it again here: {each}"


def _elsewhere(params: Mapping[str, Any], here: Mapping[str, Any]) -> dict[str, tuple[Any, Any]]:
    """Each service of `here` that would not answer the run with `params` as it was asked, with
    both. The reconciler and the sources are those the run works by (`Run`).

    | the service        | answers the run when                                   |
    |--------------------|--------------------------------------------------------|
    | the sources        | every source the run names is one of them              |
    | any other          | it is the one the run names, or the run names none     |"""
    carried = (params.get(CONFIG_PARAM) or {}).get("bindings", {})
    run = asked_of(dict(params))
    names = [source.name for source in run.sources]
    asked = {**carried, "reconcile": run.reconcile, "sources": names}

    def answers(name: str, service: Any) -> bool:
        if name == "sources":
            return set(names) <= set(service)
        return name not in asked or asked[name] == service

    return {
        name: (asked[name], service)
        for name, service in here.items()
        if not answers(name, service)
    }


def registration(answer: Answering, services: Mapping[str, Any] | None = None) -> Registration:
    """The workflow `research` registered, each run answered by `answer` its task id, and refused
    before it asks anything when its config names another of `services` than the one here.

    The measured budget holds each of a step's leads to an equal share of what the run had left of
    its budget when the step began, each of a lead's reads to an equal share of the lead's, and
    each of a read's judgments to a share of the read's, so a step spends at most what was left
    plus one call for each read and judgment. A judgment refused leaves its claim unjudged; if
    acting brought the cost to the budget, the scores after it are refused. The report then holds
    the evidence of the steps before the refusal, and that step's reads when only its scores or
    judgments were refused, and says it stopped for the budget, and which budget that was
    (`refused`). A service's cap that runs out refuses its call the same way (`capped`).

    A run with sources that charge sets part of its budget aside for them (`sources.set_aside`),
    and the measured budget is the rest. What the sources charge stays within their part. The
    models' last calls can pass theirs, as above, and the run's whole budget by as much. Its `cost`
    is both, and `charged` what the sources were paid."""

    def register(engine: Any) -> None:
        @engine.register_task(WORKFLOW, default_max_attempts=1)
        def task(params: dict[str, Any], ctx: Any) -> dict[str, Any]:
            asked, adapted, session = asked_of(params), _adapt_ctx(ctx), str(ctx.task_id)
            if (attempt := adapted.attempt.number) > 1:
                raise Retried(attempt)
            if differ := _elsewhere(params, services or {}):
                raise AskedElsewhere(differ)
            refusals: list[BudgetRefused] = []

            @op_layer
            def noted(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
                try:
                    return (yield op)
                except BudgetRefused as refusal:
                    refusals.append(refusal)
                    raise

            sources, paid = {source.name: source for source in asked.sources}, list[float]()

            @op_layer
            def paying(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
                replied = yield op
                match op:
                    case Step(op=CallTool(name=name, args=args)) if name == SOURCE_TOOL:
                        paid.append(charged(sources, args["source"], replied))
                    case _:
                        pass
                return replied

            aside = set_aside(asked.budget, asked.sources)
            handler = DurableHandler(
                adapted,
                OpenedWhenAsked(partial(answer, session)),
                op_layers=[noted, capped, paying],
                budget=MeasuredBudget(
                    run_id=session, overall=asked.budget - aside, on_exhaust="fail"
                ),
            )
            report = handler.run(
                lambda: research(
                    asked.question,
                    asked.cells,
                    steps=asked.steps,
                    pick=PICKS[asked.pick],
                    second_source=asked.second_source,
                    until_settled=asked.until_settled,
                    reconcile=asked.reconcile is not None,
                    sources=asked.sources,
                    aside=aside,
                )
            )
            stopping = refusals[-1:] if report["stopped"] == "budget" else []
            refused = next(map(budget_of, stopping), None)
            ended = {**report, "refused": refused, "cost": handler.share().spent + sum(paid)}
            return {**ended, "charged": sum(paid)} if sources else ended

    return register


@dataclass(frozen=True)
class Researched:
    """A run worked to its end: its task, which its spans carry as their session, and its
    report."""

    task: UUID
    report: dict[str, Any]


def _stands(store: Path, task: UUID) -> TaskSnapshot | None:
    with operating.opened(store, "default") as engine:
        return engine.fetch_task_result(task)


class UntilItEnds(operating.Stop):
    """The stop of a worker that works for one run: requested once no run is ready and that one is
    not asleep."""

    def __init__(self, store: Path, task: UUID) -> None:
        super().__init__()
        self._store, self._task = store, task

    def wait(self, seconds: float) -> None:
        match _stands(self._store, self._task):
            case TaskSnapshot(state=TaskState.SLEEPING):
                super().wait(seconds)
            case _:
                self.request()


def investigate(store: Path, register: Registration, wanted: RunRequestRecord) -> Researched:
    """Start `wanted` in `store`, work the store's ready runs until none is left, and return the
    run. One that sleeps, until a source can be asked again, is worked again as it wakes. A task
    that ends other than completed raises `Incomplete`."""
    (run,) = operating.start_runs(store, register, [wanted])
    operating.work(store, register, stop=UntilItEnds(store, run.task_id))
    ended = _stands(store, run.task_id)
    match ended:
        case TaskSnapshot(state="completed", result=report):
            return Researched(run.task_id, report)
        case _:
            raise Incomplete(ended)


class Retried(Unretryable):
    """A research task's attempt after its first. A service's cap keeps no checkpoint, so a later
    attempt would ask it again and could find room where the first was refused."""

    def __init__(self, attempt: int) -> None:
        super().__init__(attempt)
        self.attempt = attempt

    def __str__(self) -> str:
        return f"a research task runs in one attempt, and this is attempt {self.attempt}"


class Incomplete(RuntimeError):
    """A research task that ended other than completed: `snapshot` says how."""

    def __init__(self, snapshot: TaskSnapshot | None) -> None:
        super().__init__(snapshot)
        self.snapshot = snapshot

    def __str__(self) -> str:
        match self.snapshot:
            case TaskSnapshot(failure=failure) if failure is not None:
                return f"the research did not complete: {failure}"
            case _:
                return f"the research did not complete: {self.snapshot!r}"
