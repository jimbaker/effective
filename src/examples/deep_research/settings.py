"""What a research run is asked, as one config: its question and cells, how far it may go, and how
it picks its leads. The question is a layer over `RESEARCH`, the command line another layer over
that, and the resolved `Research` is what the run's durable task keeps as its params. What answers
the run, its search API and its models, is the deployment's (`deployment.py`)."""

import re
from collections.abc import Callable, Sequence
from itertools import takewhile
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from effective import config as cfg
from effective.cli import command, shows_config
from effective.command import Refusal, Said
from effective.config.combinator import Value
from effective.markdown import markdown

BUDGET = 1.0
"""The dollars a run's model calls may report before the run is refused more. A two-step crawl of
LangGraph on 2026-11-18 reported $0.069 across 120 reads and scores, summed from
`effective.cost.usd` on its spans."""

type Budget = Annotated[float, Field(ge=0, allow_inf_nan=False)]
"""A budget in dollars: a finite amount, zero or more."""

type Steps = Annotated[int, Field(ge=1)]
"""How many steps a search may take, at least one."""

type PickName = Literal["worth", "in order", "everything"]
"""How a step picks its leads: the two worth most, the first two queued, or every lead queued."""

type Reconciler = Literal["gpt-6-luna"]
"""The models a deployment may reconcile with: those `reconciler.PRICES` prices."""


def _named_and_asked(cells: dict[str, str]) -> dict[str, str]:
    if not cells:
        raise ValueError("a question asks at least one cell")
    for name, asks in cells.items():
        if not CELL.fullmatch(name):
            raise Unnamed(name)
        if not asks.strip():
            raise Unasked(name)
    return cells


type Subject = Annotated[str, Field(pattern=r"\S")]
"""What a run researches: a subject, such as a framework's name, of more than white space."""

type Cells = Annotated[dict[str, str], AfterValidator(_named_and_asked)]
"""Cells, at least one, each named as a config can hold it and asking something, however they were
given."""


class Settings(BaseModel):
    """How far a run may go and how it searches, each with its default."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)
    steps: Steps = 6
    """Steps the search may take; each acts on the leads it picks."""
    budget: Budget = BUDGET
    """The run's budget: dollars its model calls may report before the next is refused."""
    pick: PickName = "worth"
    """How a step picks its leads: the two worth most, the first two queued, or every one."""
    second_source: bool = True
    """Send a search away from the one site that quotes a cell's value."""
    until_settled: bool = True
    """Stop once every cell is settled, rather than when the steps or leads run out."""


SETTINGS = cfg.of(Settings)
"""How far a run may go and how it searches, each with its default."""

RESEARCH = cfg.union(cfg.declare("question", cfg.STR), SETTINGS)
"""Every setting of a run but its cells, which join it by `union`. The question is declared, for a
layer to fill."""


class Research(Settings):
    """One run, as `RESEARCH` and its layers resolve."""

    question: Subject
    """What is researched: a subject, such as a framework's name."""
    cells: Cells
    """The facts a satisfactory answer states, each `name="what it asks"`."""


def asking(question: str, cells: dict[str, str], layer: str = "question") -> cfg.Config:
    """`RESEARCH` with `cells`, one mapping whose keys must be config names, asking `question` as
    the layer `layer`."""
    asked = cfg.union(RESEARCH, cfg.given("cells", dict(cells)))
    return cfg.over(asked, cfg.given("question", question), layer=layer)


def chosen(config: cfg.Config, layer: str = "cli", **settings: Value) -> cfg.Config:
    """`config` with each setting given a value, as the layer `layer`."""
    return cfg.over(
        config, cfg.union(*(cfg.given(k, v) for k, v in settings.items())), layer=layer
    )


CELL = re.compile(r"[a-z](?:[a-z0-9]|_(?!_))*")
"""A cell's name: a config name, which starts with a lowercase letter and holds lowercase letters,
digits and single underscores, since a run's cells are part of its config."""


class NotACell(ValueError):
    """What a command line gives as a cell that is none."""


class Unpaired(NotACell):
    """A cell given on the command line as something other than `name="what it asks"`."""

    def __init__(self, pair: str) -> None:
        super().__init__(pair)
        self.pair = pair

    def __str__(self) -> str:
        return f'a cell is name="what it asks", not {self.pair!r}'


class Unasked(NotACell):
    """A cell that asks nothing."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"the cell {self.name!r} asks nothing"


class Unnamed(NotACell):
    """A cell's name that a config cannot hold as a setting's name."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return (
            "a cell's name starts with a lowercase letter and holds lowercase letters, digits and"
            f" single underscores, not {self.name!r}"
        )


class Repeated(NotACell):
    """Two cells under one name."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"two cells are named {self.name!r}"


def cells_of(pairs: Sequence[str]) -> dict[str, str]:
    """Each `name="what it asks"` pair as a cell, refusing a pair that is not one
    (`Unpaired`), a name a config cannot hold (`Unnamed`), and a second cell of one name
    (`Repeated`)."""
    cells: dict[str, str] = {}
    for pair in pairs:
        name, sep, asks = pair.partition("=")
        if not sep or not name or not asks.strip():
            raise Unpaired(pair)
        if name in cells:
            raise Repeated(name)
        if not CELL.fullmatch(name):
            raise Unnamed(name)
        cells[name] = asks
    return cells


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
        except NotACell as refused:
            return Refusal(t"{refused}")
        return built(cfg.union(config, cfg.given("cells", cells)))(
            [argv[0], *argv[1 + len(pairs) :]]
        )

    return shows_config(said)
