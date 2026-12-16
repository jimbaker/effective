"""Grouping the spellings of a value the pages disagree on, in a world of two pages that each state
every cell in words of their own, with a fake model that judges each quote and groups the values.

Predicted from `PAGES` and `SAME` before the rows ran:

| the case                                         | the answer                               |
|--------------------------------------------------|------------------------------------------|
| two spellings of one maintainer, on two hosts    | one value, settled, in two rounds        |
| the same two pages, read without reconciling     | contested, since each spelling has one   |
| a value both pages spell alike                   | settled, and never grouped               |
| a grouping that changes every round              | each spelling apart, so contested        |
| a budget that refuses a grouping                 | contested, and no later cell is grouped  |
"""

import re
from types import SimpleNamespace
from typing import Any

import pytest
from _shapes import Shape, run, sweep

from effective.api import Effect
from effective.domain import Answers, AskLLM, CallTool, DomainOp, Judge
from effective.govern import BudgetRefused, Exceeded
from effective.interpreters.openai import GPT6_LUNA
from effective.interpreters.web import Hit, Searched
from effective.ops import Step
from effective.spend import TokenBudget
from examples.deep_research.grouping import Entity, Grouping, regroup
from examples.deep_research.judging import Support, canonical, stated
from examples.deep_research.kestrel import claim, html_page
from examples.deep_research.phases import GROUPING, phase
from examples.deep_research.reconciler import OpenAIStructured
from examples.deep_research.research import Read, research

QUESTION = "Kestrel framework"
CELLS = {
    "funder": "who pays for it",
    "language": "the language it is written in",
    "maintainer": "the company or project that maintains it",
}
A, B = "https://a.example/docs", "https://b.example/blog"
STATED = {
    A: {
        "funder": ("Acme Corp", "Acme Corp funds Kestrel"),
        "language": ("Python", "Kestrel is written in Python"),
        "maintainer": ("Orbital Inc.", "maintained by Orbital Inc."),
    },
    B: {
        "funder": ("Acme", "Acme pays for Kestrel"),
        "language": ("python", "its code is python"),
        "maintainer": ("Orbital", "Orbital maintains Kestrel"),
    },
}
"""What each page states of each cell: the value, and its words."""

SAME = {
    "acme": "acme", "acme corp": "acme", "orbital": "orbital", "orbital inc": "orbital",
}  # fmt: skip
"""Each spelling's entity, as the fake model groups them."""

LISTED = re.compile(r"\[\[ ## data listed ## \]\]\n(.*?)\n\[\[ ## end ## \]\]")


def groups_in(text: str) -> list[list[str]]:
    """Each group's members, as the grouping prompt lists them."""
    return [found.split(", ") for found in LISTED.findall(text)]


class Model:
    """The two pages, found by every search; a reader that claims what each states; and a
    reconciler that judges every quote "yes" and groups values by `SAME`."""

    def __init__(self) -> None:
        self.groupings: list[list[list[str]]] = []

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case CallTool(name="search", args={"queries": [str(query)]}):
                return Searched(hits=[Hit(query=query, title=url, url=url) for url in STATED])
            case CallTool(name="fetch", args={"url": str(url)}):
                return html_page(url, ". ".join(quote for _, quote in STATED[url].values()))
            case Judge():
                return Answers.model_validate({"settles": {"p": 0.6}})
            case AskLLM(messages=messages, response_schema=schema):
                return self.answer(schema, " ".join(m.content for m in messages))
        raise TypeError(f"not asked by the research: {op!r}")

    def answer(self, schema: Any, text: str) -> Any:
        if schema is Grouping:
            self.groupings.append(groups_in(text))
            return self.group(self.groupings[-1])
        if schema is Support:
            (value,) = [v for said in STATED.values() for v, q in said.values() if q in text]
            return Support(supports="yes", value=value, subject="main", reason="it says so")
        (url,) = [url for url in STATED if url in text]
        claims = [
            claim(cell=c, value=v, quote=q, about=QUESTION) for c, (v, q) in STATED[url].items()
        ]
        return Read(claims=claims, leads=[])

    def group(self, groups: list[list[str]]) -> Grouping:
        """Every listed value, grouped by its entity in `SAME`."""
        entities: dict[str, list[str]] = {}
        for member in (member for group in groups for member in group):
            entities.setdefault(SAME[member], []).append(member)
        return Grouping(entities=[Entity(canonical=c, members=m) for c, m in entities.items()])


def reconciled(_run_id: str) -> Effect[dict[str, Any]]:
    return (yield from research(QUESTION, CELLS, steps=1, reconcile=True))


def quoted(_run_id: str) -> Effect[dict[str, Any]]:
    return (yield from research(QUESTION, CELLS, steps=1))


def values(report: dict[str, Any]) -> dict[str, str | None]:
    return {cell: found and found["value"] for cell, found in report["cells"].items()}


SETTLED = {"funder": "acme", "language": "python", "maintainer": "orbital"}


def test_two_spellings_of_one_value_settle_a_cell_as_one(backend):
    model = Model()
    report = run(backend, reconciled, model).snap.result
    assert values(report) == SETTLED
    assert report["cells"]["maintainer"]["sources"] == [A, B]
    assert report["stopped"] == "settled"
    assert {(c["cell"], c["counted"]) for c in report["claims"]} == set(SETTLED.items())


def test_a_cell_is_grouped_until_two_rounds_agree_and_a_settled_one_is_not_asked_about(backend):
    model = Model()
    grouping = run(backend, reconciled, model)
    phases = [phase(key) for key in backend.checkpoint_keys(grouping.task)]
    assert phases.count(GROUPING) == len(model.groupings)
    assert model.groupings == [
        [["acme"], ["acme corp"]],
        [["acme", "acme corp"]],
        [["orbital"], ["orbital inc"]],
        [["orbital", "orbital inc"]],
    ]


def test_without_a_reconciler_two_spellings_leave_their_cell_contested(backend):
    model = Model()
    report = run(backend, quoted, model).snap.result
    assert values(report) == {"funder": None, "language": "python", "maintainer": None}
    assert (report["stopped"], model.groupings) == ("steps", [])


class Flipping(Model):
    """A model that merges a cell's spellings one round and splits them the next."""

    def group(self, groups: list[list[str]]) -> Grouping:
        if len(groups) == 1:
            return Grouping(entities=[Entity(canonical=m, members=[m]) for m in groups[0]])
        return super().group(groups)


def test_a_grouping_the_model_does_not_hold_to_settles_nothing(backend):
    report = run(backend, reconciled, Flipping()).snap.result
    assert values(report) == {"funder": None, "language": "python", "maintainer": None}
    assert {c["counted"] for c in report["claims"] if c["cell"] == "funder"} == {
        "acme",
        "acme corp",
    }


class Renaming(Model):
    """A model that merges a cell's spellings, and names the group otherwise each round."""

    def group(self, groups: list[list[str]]) -> Grouping:
        (merged,) = super().group(groups).entities
        named = sorted(merged.members)[len(self.groupings) % 2]
        return Grouping(entities=[Entity(canonical=named, members=merged.members)])


def test_a_grouping_that_only_renames_its_groups_has_settled(backend):
    report = run(backend, reconciled, Renaming()).snap.result
    assert {cell for cell, value in values(report).items() if value is not None} == set(SETTLED)


class Refusing(Model):
    """A model whose second grouping the budget refuses."""

    def run(self, op: DomainOp[Any]) -> Any:
        if isinstance(op, AskLLM) and op.response_schema is Grouping and self.groupings:
            raise BudgetRefused(Step("group", op), Exceeded(1.0, 1.0))
        return super().run(op)


def test_a_budget_that_refuses_a_grouping_ends_the_run_with_the_spellings_apart(backend):
    model = Refusing()
    report = run(backend, reconciled, model).snap.result
    assert values(report) == {"funder": None, "language": "python", "maintainer": None}
    assert report["stopped"] == "budget"
    assert model.groupings == [[["acme"], ["acme corp"]]]


def test_a_crash_after_every_step_converges(backend):
    def settled(run_id: str) -> Effect[dict[str, Any]]:
        return values((yield from reconciled(run_id)))

    sweep(
        backend,
        Shape(spellings={"cells": settled}, domain=Model, answer=lambda: SETTLED),
        "cells",
    )


class OutOfSearches(Model):
    """A model whose searches a budget refuses after the first step's two."""

    def __init__(self) -> None:
        super().__init__()
        self.searches = 0

    def run(self, op: DomainOp[Any]) -> Any:
        if isinstance(op, CallTool) and op.name == "search":
            self.searches += 1
            if self.searches > 2:
                raise BudgetRefused(Step("search", op), Exceeded(1.0, 1.0))
        return super().run(op)


def test_a_run_a_budget_stopped_asks_for_no_grouping_and_says_the_budget_stopped_it(backend):
    """Grouping would settle every cell, and the run would say it stopped because they were."""

    def longer(_run_id: str) -> Effect[dict[str, Any]]:
        return (yield from research(QUESTION, CELLS, steps=3, reconcile=True))

    model = OutOfSearches()
    report = run(backend, longer, model).snap.result
    assert (report["stopped"], model.groupings) == ("budget", [])


def test_one_value_written_in_two_unicode_forms_is_one_value():
    assert canonical("Caf\u00e9 Labs.") == canonical("cafe\u0301  labs")


@pytest.mark.parametrize("said", ["2031.\n", "acme . ", ". acme", " . acme.. .\t", "\u0130."])
def test_a_canonical_value_is_its_own_canonical_form(said):
    """A report counts a claim under it and settles a cell under it, so the two are one key."""
    assert canonical(canonical(said)) == canonical(said)


@pytest.mark.parametrize(
    ("verdict", "subject", "value"),
    [("partly", "main", "2031"), ("no", "main", "2031"), ("yes", "other", "2031"),
     ("yes", "main", " .")],
)  # fmt: skip
def test_a_quote_counts_only_when_it_states_a_value_for_the_question_s_own_subject(
    verdict, subject, value
):
    said = Support(supports=verdict, value=value, subject=subject, reason="r")
    assert not stated(said)


def test_the_openai_caller_holds_its_estimate_and_settles_the_tokens_spent(tmp_path):
    usage = SimpleNamespace(
        prompt_tokens=400,
        completion_tokens=100,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
        input_tokens=None,
    )
    answer = Support(supports="yes", value="yes", subject="main", reason="r")
    held: list[int] = []
    budget = TokenBudget(tmp_path / "spend", 10_000)

    def parse(**_: Any) -> Any:
        held.append(budget.spent)
        message = SimpleNamespace(parsed=answer)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=parse)))
    caller = OpenAIStructured("gpt-6-luna", budget, 1_500, client)
    parsed, used = caller(AskLLM(messages=[], response_schema=Support))
    assert (parsed, held, budget.spent) == (answer, [1_500], 500)
    assert used.cost == pytest.approx(
        (400 * GPT6_LUNA.input_per_1m + 100 * GPT6_LUNA.output_per_1m) / 1e6
    )


class Answering(Model):
    """A model whose every grouping is `entities`."""

    def __init__(self, entities: list[Entity]) -> None:
        super().__init__()
        self.entities = entities

    def group(self, groups: list[list[str]]) -> Grouping:
        return Grouping(entities=self.entities)


@pytest.mark.parametrize(
    ("entities", "regrouped"),
    [
        (
            [Entity(canonical="beta", members=["alpha"])],
            (("alpha", ("alpha",)), ("beta", ("beta",))),
        ),
        (
            [Entity(canonical="proprietary", members=["alpha", "beta"])],
            (("alpha", ("alpha", "beta")),),
        ),
        (
            [Entity(canonical="beta", members=["alpha", "beta", "gamma"])],
            (("beta", ("alpha", "beta")),),
        ),
        (
            [
                Entity(canonical="alpha", members=["alpha"]),
                Entity(canonical="beta", members=["alpha", "beta"]),
            ],
            (("alpha", ("alpha",)), ("beta", ("beta",))),
        ),
    ],
    ids=[
        "a name naming a left-out value",
        "a name that is no value",
        "an invented member",
        "a member placed twice",
    ],
)
def test_a_regrouping_names_each_entity_by_one_of_its_values(backend, entities, regrouped):
    def once(_run_id: str) -> Effect[Any]:
        groups = (("alpha", ("alpha",)), ("beta", ("beta",)))
        return (yield from regroup(QUESTION, "maintainer", "who", groups))

    result = run(backend, once, Answering(entities)).snap.result
    assert tuple((name, tuple(members)) for name, members in result) == regrouped
