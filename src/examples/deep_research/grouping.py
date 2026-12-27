"""Grouping the spellings of a cell's values: which of the values found name one thing in the
world, asked of the reconciling model until it answers the same grouping twice."""

from collections.abc import Mapping, Sequence
from functools import partial
from string.templatelib import Template
from typing import assert_never

from pydantic import BaseModel

from effective import story
from effective.api import Effect, ask_llm, scoped
from effective.channels import Field, render
from effective.combinators import Converged, Settled, Unconverged, fixpoint
from effective.keys import Name, compose_key
from effective.markdown import plain
from examples.deep_research.judging import RECONCILER, canonical
from examples.deep_research.words import fact, listed

ROUNDS = 3
"""Rounds a cell's grouping may take to settle."""


class Entity(BaseModel):
    canonical: str
    members: list[str]


class Grouping(BaseModel):
    entities: list[Entity]


def grouping(question: str, cell: str, asks: str, groups: Mapping[str, Sequence[str]]) -> Template:
    """The values found for one cell, as currently grouped, for the model to regroup."""
    joined_members = {name: ", ".join(sorted(members)) for name, members in groups.items()}
    current = [t"- {name:data}: {listed:data}\n" for name, listed in joined_members.items()]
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
    named = canonical(label)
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
            m for m in dict.fromkeys(map(canonical, entity.members)) if m in values - placed
        ]
        if members:
            after.append(_group(entity.canonical, members))
            placed.update(members)
    after.extend((value, (value,)) for value in sorted(values - placed))
    return tuple(sorted(after))


def _one_name(
    result: tuple[dict[str, str], bool], question: str, cell: str, *_: object
) -> story.Outcome:
    names, refused = result
    if refused:
        return story.Outcome(
            t"{fact(cell)}: not compared, as a limit was reached", standing="refused"
        )
    alike = {name: [v for v, n in names.items() if n == name] for name in names.values()}
    said = "; ".join(plain(t"{listed(same)} are one") for same in alike.values() if len(same) > 1)
    return story.Outcome(
        t"{fact(cell)}: {said or 'no two values were found to name one thing'}", standing="checked"
    )


@story.step(
    "Ask whether two values name one thing",
    reason="One name spelled two ways is not a disagreement",
    outcome=_one_name,
)
def grouped(
    question: str, cell: str, asks: str, values: Sequence[str]
) -> Effect[tuple[dict[str, str], bool]]:
    """Each of `values` by the name of its group, one of the group's values, and whether a budget
    refused a round. Until two rounds in a row group the values alike, each names itself: a
    grouping the model does not hold to settles no cell."""
    settled: Settled[Groups] = yield from scoped(
        compose_key(t"cell:{Name(cell)}"),
        lambda: fixpoint(
            tuple((value, (value,)) for value in values),
            partial(regroup, question, cell, asks),
            budget=ROUNDS,
            converged=_same_partition,
            kind="reconcile",
        ),
    )
    match settled:
        case Converged(value=groups):
            return {member: name for name, members in groups for member in members}, False
        case Unconverged(cause=cause):
            return {value: value for value in values}, cause == "governed"
        case unreachable:
            assert_never(unreachable)
