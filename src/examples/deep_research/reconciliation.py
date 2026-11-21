"""Reconciling a research run's claims with a second model: the workflow, with no I/O of its own.
`reconcile.py` is the command that runs it, and says what it does and why."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from functools import partial
from string.templatelib import Template
from typing import Any, Literal, assert_never

from pydantic import BaseModel

from effective.api import Effect, ask_llm, gather, scoped
from effective.channels import Field, render
from effective.combinators import Converged, Settled, Unconverged, fixpoint
from effective.govern import BudgetRefused
from effective.interpreters.web import host
from effective.keys import Name, compose_key
from examples.deep_research import judging
from examples.deep_research.judging import RECONCILER, Support, judge_claim, stated
from examples.deep_research.research import _settled

type Reconciled = Literal["judged", "budget"]
"""How reconciling ended: every located claim judged and every cell grouped, or a budget refused a
call."""

ROUNDS = 3
"""Grouping rounds per cell before it reports the grouping as it stands."""


class Entity(BaseModel):
    canonical: str
    members: list[str]


class Grouping(BaseModel):
    entities: list[Entity]


def grouping(question: str, cell: str, asks: str, groups: Mapping[str, Sequence[str]]) -> Template:
    """The values found for one cell, as currently grouped, for the model to regroup."""
    current = t""
    for canonical, members in groups.items():
        listed = ", ".join(sorted(members))
        current += t"- {canonical:data}: {listed:data}\n"
    entities = Field(list[Entity])
    return t"""Values found for {question}'s cell `{cell}` ({asks}), grouped into entities, one
for each distinct real-world value:
{current}
Return the grouping you judge correct: merge groups that name the same thing (spellings, legal
suffixes, a license and its long name), and split a group whose members name different things.
Every member above belongs to exactly one entity; give each entity a short canonical name. Return
the grouping unchanged if it is already correct: {entities}"""


type Group = tuple[str, tuple[str, ...]]
"""An entity: its name, which is one of its values, and the canonical values it groups."""
type Groups = tuple[Group, ...]


def _group(label: str, members: Sequence[str]) -> Group:
    """`members` as one entity, named by `label` when the label is one of them: a name the model
    makes up is never a cell's value."""
    named = judging.canonical(label)
    return (named if named in members else min(members), tuple(sorted(members)))


def _partition(groups: Groups) -> frozenset[frozenset[str]]:
    return frozenset(frozenset(members) for _, members in groups)


def _same_partition(before: Groups, after: Groups) -> bool:
    """The same values grouped together; the names are not compared."""
    return _partition(before) == _partition(after)


def regroup(question: str, cell: str, asks: str, groups: Groups) -> Effect[Groups]:
    """The model's regrouping of `groups`. A value it names twice stays where it first named it, a
    value it invents is dropped, and a value it leaves out keeps a group of its own."""
    prompt = render(grouping(question, cell, asks, dict(groups)), output=Grouping)
    answered = yield from ask_llm("group", prompt.messages, Grouping, model=RECONCILER)
    values = {value for _, members in groups for value in members}
    placed: set[str] = set()
    after: list[Group] = []
    for entity in answered.entities:
        members = [
            m
            for m in dict.fromkeys(map(judging.canonical, entity.members))
            if m in values - placed
        ]
        if members:
            after.append(_group(entity.canonical, members))
            placed.update(members)
    after.extend((value, (value,)) for value in sorted(values - placed))
    return tuple(sorted(after))


def reconcile(
    question: str,
    cells: Mapping[str, str],
    claims: Sequence[Mapping[str, Any]],
    rounds: int = ROUNDS,
) -> Effect[dict[str, Any]]:
    """Judge every claim whose quote is on its page, group each cell's stated values until a round
    groups them as the last did or `rounds` run out, and settle each cell on its entities by
    host. A claim whose quote is not on its page is reported, and not judged. The report's
    `stopped` is `judged`, or `budget` when a budget refused a call: refused while judging, no
    claim is judged and every cell is unsettled; refused while grouping a cell, that cell keeps the
    grouping its last whole round reached, and each cell after it keeps its values ungrouped."""
    claims = [claim for claim in claims if claim["cell"] in cells]
    located = [i for i, claim in enumerate(claims) if claim["located"]]
    supports: list[Support | None] = [None] * len(claims)
    stopped: Reconciled = "judged"
    try:
        judged = yield from gather(
            [partial(judge_claim, question, cells, claims[i]) for i in located]
        )
    except* BudgetRefused:
        judged, stopped = [None] * len(located), "budget"
    for i, support in zip(located, judged, strict=True):
        supports[i] = support
    pairs = list(zip(claims, supports, strict=True))
    entity_of: dict[tuple[str, str], str] = {}
    converged: dict[str, bool] = {}
    for cell, asks in cells.items():
        values = sorted(
            {judging.canonical(s.value) for c, s in pairs if c["cell"] == cell and s and stated(s)}
        )
        if stopped == "budget":
            groups, converged[cell] = tuple((v, (v,)) for v in values), not values
        else:
            groups, converged[cell], refused = yield from _grouped(
                question, cell, asks, values, rounds
            )
            if refused:
                stopped = "budget"
        entity_of |= {(cell, member): name for name, members in groups for member in members}
    return {
        "cells": {cell: _settle(cell, pairs, entity_of) for cell in cells},
        "converged": converged,
        "claims": [
            {
                **claim,
                "support": None if support is None else support.model_dump(),
                "entity": _entity(claim, support, entity_of),
            }
            for claim, support in pairs
        ],
        "stopped": stopped,
    }


def _grouped(
    question: str, cell: str, asks: str, values: Sequence[str], rounds: int
) -> Effect[tuple[Groups, bool, bool]]:
    """`values` grouped into entities, whether the grouping converged, and whether a budget
    refused a round; a cell with no values asks nothing."""
    if not values:
        return (), True, False
    initial: Groups = tuple((value, (value,)) for value in values)
    settled: Settled[Groups] = yield from scoped(
        compose_key(t"cell:{Name(cell)}"),
        lambda: fixpoint(
            initial,
            partial(regroup, question, cell, asks),
            budget=rounds,
            converged=_same_partition,
        ),
    )
    match settled:
        case Converged(value=groups):
            return groups, True, False
        case Unconverged(value=groups, cause=cause):
            return groups, False, cause == "governed"
        case unreachable:
            assert_never(unreachable)


def _entity(
    claim: Mapping[str, Any], support: Support | None, entity_of: Mapping[tuple[str, str], str]
) -> str | None:
    if support is None or not stated(support):
        return None
    return entity_of.get((claim["cell"], judging.canonical(support.value)))


def _settle(
    cell: str,
    pairs: Sequence[tuple[Mapping[str, Any], Support | None]],
    entity_of: Mapping[tuple[str, str], str],
) -> dict[str, Any] | None:
    """The cell's entity stated by at least two hosts and more than any other, with its pages."""
    hosts: dict[str, set[str]] = defaultdict(set)
    sources: dict[str, set[str]] = defaultdict(set)
    for claim, support in pairs:
        if claim["cell"] == cell and (entity := _entity(claim, support, entity_of)) is not None:
            hosts[entity].add(host(claim["url"]))
            sources[entity].add(claim["url"])
    value = _settled(hosts)
    return None if value is None else {"value": value, "sources": sorted(sources[value])}
