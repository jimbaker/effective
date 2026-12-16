"""What a research run is asked, as one config: every setting a run reads, with its default, so a
run's whole configuration is one resolved `Research`. The question and its cells are layers over
`RESEARCH`, a framework or the command line another layer over those, and the resolved run is what
its durable task keeps as its params. Reading it needs no service."""

import re
from collections.abc import Callable, Sequence
from itertools import takewhile
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from effective import config as cfg
from effective.cli import command, shows_config
from effective.command import Refusal, Said
from effective.config.combinator import Value
from effective.handlers.base import digest_atom
from effective.interpreters.web import SearchProvider
from effective.keys import Subject, compose_key
from effective.markdown import markdown

SEARCHES = 24
"""Search requests a run may send: two leads a step, a query each, for the default steps. A
Tavily basic search costs one credit, so for Tavily it is credits."""

BUDGET = 1.0
"""The dollars a run's model calls may report before the run is refused more. A two-step crawl of
LangGraph on 2026-11-18 reported $0.069 across 120 reads and scores, summed from
`effective.cost.usd` on its spans."""

type Budget = Annotated[float, Field(ge=0, allow_inf_nan=False)]
"""A budget in dollars: a finite amount, zero or more."""

type PickName = Literal["worth", "in order", "everything"]

type Reconciler = Literal["gpt-6-luna"]
"""The models a run may reconcile with: those `reconciler.PRICES` prices."""
"""How a step picks its leads: the two worth most, the first two queued, or every lead queued."""

RESEARCH = cfg.union(
    cfg.declare("question", cfg.STR),
    cfg.given("steps", 6),
    cfg.given("model", "haiku"),
    cfg.given("search", "tavily"),
    cfg.given("held", False),
    cfg.given("searches", SEARCHES),
    cfg.given("budget", BUDGET),
    cfg.given("pick", "worth"),
    cfg.given("second_source", True),
    cfg.given("until_settled", True),
    cfg.given("reconcile", None, cfg.optional(cfg.STR)),
)
"""Every setting of a run but its cells, which join it by `union`, and its question, which is
declared for a layer to fill. `model` reads the pages; `search` names the search API and `held`
replays its kept responses; `searches` caps the requests sent from the run's directory;
`budget` bounds the dollars the run's model calls report; `reconcile` names the
OpenAI model that judges each claim, or `None` for the quote check alone."""


def _named_and_asked(cells: dict[str, str]) -> dict[str, str]:
    for name, asks in cells.items():
        if not CELL.fullmatch(name):
            raise Unnamed(name)
        if not asks.strip():
            raise Unasked(name)
    return cells


type Cells = Annotated[dict[str, str], AfterValidator(_named_and_asked)]
"""Cells, each named as a config can hold it and asking something, however they were given."""


class Research(BaseModel):
    """One run, as `RESEARCH` and its layers resolve; each `cells.NAME` is a key of `cells`."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)
    question: str
    """What is researched: a subject, such as a framework's name."""
    cells: Cells
    """The facts a satisfactory answer states, each `name="what it asks"`."""
    steps: int
    """Steps the search may take; each acts on the leads it picks."""
    model: str
    """The `claude -p` model that reads each page."""
    search: SearchProvider
    """The search API: Tavily with `TAVILY_API_KEY`, or Brave with `BRAVE_SEARCH_API_KEY`."""
    held: bool
    """Replay the searches kept in the run's directory, with no search key and no search spend."""
    searches: int
    """Search requests the run's directory may send, counting earlier runs there."""
    budget: Budget
    """The run's budget: dollars its model calls may report before the next is refused."""
    pick: PickName
    """How a step picks its leads: the two worth most, the first two queued, or every one."""
    second_source: bool
    """Send a search away from the one host that quotes a cell's value."""
    until_settled: bool
    """Stop once every cell is settled, rather than when the steps or leads run out."""
    reconcile: Reconciler | None
    """The OpenAI model that judges each claim's quote, with `OPENAI_API_KEY`."""


def asking(question: str, cells: dict[str, str], layer: str = "question") -> cfg.Config:
    """`RESEARCH` with `cells`, one mapping whose keys must be config names, asking `question` as
    the layer `layer`. A layer changes the cells as a whole; `TRACKED` binds each cell as a
    setting of its own, so a layer may change one."""
    asked = cfg.union(RESEARCH, cfg.given("cells", dict(cells)))
    return cfg.over(asked, cfg.given("question", question), layer=layer)


def chosen(config: cfg.Config, layer: str = "cli", **settings: Value) -> cfg.Config:
    """`config` with each setting given a value, as the layer `layer`; a setting given `None` is
    left as `config` has it."""
    given = [
        cfg.given(name, value, cfg.optional(cfg.STR))
        if name == "reconcile"
        else cfg.given(name, value)
        for name, value in settings.items()
        if value is not None
    ]
    return cfg.over(config, cfg.union(*given), layer=layer) if given else config


CELL = re.compile(r"[a-z](?:[a-z0-9]|_(?!_))*")
"""A cell's name: a config name, which starts with a lowercase letter and holds lowercase letters,
digits and single underscores, since a run's cells are part of its config."""


class Unpaired(ValueError):
    """A cell given on the command line as something other than `name="what it asks"`."""

    def __init__(self, pair: str) -> None:
        super().__init__(pair)
        self.pair = pair

    def __str__(self) -> str:
        return f'a cell is name="what it asks", not {self.pair!r}'


class Unasked(ValueError):
    """A cell that asks nothing."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"the cell {self.name!r} asks nothing"


class Unnamed(ValueError):
    """A cell's name that a config cannot hold as a setting's name."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return (
            "a cell's name starts with a lowercase letter and holds lowercase letters, digits and"
            f" single underscores, not {self.name!r}"
        )


def cells_of(pairs: Sequence[str]) -> dict[str, str]:
    """Each `name="what it asks"` pair as a cell, refusing a pair that is not one
    (`Unpaired`) and a name a config cannot hold (`Unnamed`)."""
    cells = {}
    for pair in pairs:
        name, sep, asks = pair.partition("=")
        if not sep or not name or not asks:
            raise Unpaired(pair)
        if not CELL.fullmatch(name):
            raise Unnamed(name)
        cells[name] = asks
    return cells


ANSWERING = ("model", "search", "held", "searches", "budget", "reconcile")
"""The settings that decide what answers a run and what it may spend: the reader, the search API,
whether its searches are kept ones, its search cap, its dollar budget and its reconciler."""


def task_name(asked: Research) -> str:
    """The name a run's task is queued under: its answering settings' digest. A store's worker
    claims only the names it registers, so a command runs the tasks queued with its own
    answering settings, and leaves any other queued in its store to a command that has them."""
    answering = {name: getattr(asked, name) for name in ANSWERING}
    return compose_key(t"research:{Subject(digest_atom(answering))}").stored()


def questioned[M: BaseModel](
    config: cfg.Config,
    model: type[M],
    run: Callable[[M], Said],
    *,
    name: str,
    required: str = "",
) -> Callable[[Sequence[str]], Said]:
    """The command `name QUESTION CELL... [FLAG...]` over `config`, resolved as `model`, then
    `run` on it: the question first, as itself or as `--question`, then each cell as
    `name="what it asks"` up to the first flag, bound as `cells`, then `config`'s flags.
    `required` names the flags a run must be given, for the usage line."""
    usage = str(markdown(t'Usage: {name} QUESTION NAME="WHAT IT ASKS"... {required} [OPTIONS]'))

    def built(asked: cfg.Config) -> Callable[[Sequence[str]], Said]:
        return command(asked, model, run, name=name, positional=("question",), usage=usage)

    def said(argv: Sequence[str]) -> Said:
        if {"-h", "--help"} & set(argv):
            return built(config)(["--help"])
        match argv:
            case ["--question", question, *rest]:
                argv = [question, *rest]
            case [flag, *rest] if flag.startswith("--question="):
                argv = [flag.removeprefix("--question="), *rest]
        pairs = list(takewhile(lambda arg: not arg.startswith("-"), argv[1:]))
        if not pairs:
            return Refusal(t'{name} asks at least one cell, name="what it asks"')
        try:
            cells = cells_of(pairs)
        except (Unpaired, Unnamed) as refused:
            return Refusal(t"{refused}")
        return built(cfg.union(config, cfg.given("cells", cells)))(
            [argv[0], *argv[1 + len(pairs) :]]
        )

    return shows_config(said)
