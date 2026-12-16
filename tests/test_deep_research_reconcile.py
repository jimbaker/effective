"""Reconciling a research run's claims, with a fake model answering each judgment from `JUDGED`
and each grouping from `SAME`.

Predicted from the tables before the rows ran:

| the claim                                        | the answer                            |
|--------------------------------------------------|---------------------------------------|
| a yes/no cell two hosts' quotes state            | settles as "yes"                      |
| a value named in a sentence about something else | counts for no host                    |
| a quote about another project                    | counts for no host                    |
| a quote from which the value is only inferred    | counts for no host                    |
| a quote that is not on its page, on two hosts    | is not judged, and counts for no host |
| two spellings of one maintainer, on two hosts    | one entity, settled, in two rounds    |
| a grouping that changes every round              | reported as not converged             |
"""

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from _shapes import Shape, run, sweep

from effective.api import Effect
from effective.cost import MeteredInterpreter, Usage
from effective.domain import AskLLM, DomainOp
from effective.engines.sqlite import SqliteApp
from effective.interpreters.openai import GPT6_LUNA
from effective.spend import TokenBudget, TokenBudgetExhausted
from examples.deep_research import __main__ as research
from examples.deep_research import reconcile as module
from examples.deep_research.judging import RECONCILER
from examples.deep_research.reconcile import Asked, reconciled
from examples.deep_research.reconciler import OpenAIStructured
from examples.deep_research.reconciliation import Entity, Grouping, Support, reconcile, regroup
from examples.deep_research.report import kept_record

QUESTION = "Kestrel framework"
CELLS = {
    "durable": "whether a run resumes from its last completed step after a crash",
    "maintainer": "the company or project that maintains it",
}
A, B, C = "https://a.example/docs", "https://b.example/blog", "https://c.example/news"


def claim(cell: str, value: str, quote: str, url: str, located: bool = True) -> dict[str, Any]:
    return {"cell": cell, "value": value, "quote": quote, "url": url, "located": located}


CLAIMS = [
    claim("durable", "Yes, a run resumes after a crash", "runs resume from the last step", A),
    claim("durable", "Yes, with its checkpointer", "the checkpointer resumes the run", B),
    claim("maintainer", "Orbital Inc.", "maintained by Orbital Inc.", A),
    claim("maintainer", "Orbital", "Orbital maintains Kestrel", B),
    claim("maintainer", "Orbital", "I recently joined Orbital", C),
    claim("maintainer", "Orbital", "Orbital's logo is in the footer", C),
    claim("maintainer", "Deep Space Office", "the Deep Space Office runs its fork", C),
    claim("maintainer", "Acme", "Acme maintains Kestrel", A, located=False),
    claim("maintainer", "Acme", "Kestrel is an Acme project", B, located=False),
]

JUDGED = {
    "runs resume from the last step": Support(
        supports="yes", value="yes", subject="main", reason="it says so"
    ),
    "the checkpointer resumes the run": Support(
        supports="yes", value="Yes", subject="main", reason="it says so"
    ),
    "maintained by Orbital Inc.": Support(
        supports="yes", value="Orbital Inc", subject="main", reason="it says so"
    ),
    "Orbital maintains Kestrel": Support(
        supports="yes", value="Orbital", subject="main", reason="it says so"
    ),
    "I recently joined Orbital": Support(
        supports="no", value="", subject="main", reason="a person joining a company"
    ),
    "Orbital's logo is in the footer": Support(
        supports="partly", value="Orbital", subject="main", reason="only inferred"
    ),
    "the Deep Space Office runs its fork": Support(
        supports="yes", value="Deep Space Office", subject="other", reason="about a fork"
    ),
    "Acme maintains Kestrel": Support(
        supports="yes", value="Acme", subject="main", reason="a quote no page holds"
    ),
    "Kestrel is an Acme project": Support(
        supports="yes", value="Acme", subject="main", reason="a quote no page holds"
    ),
}
"""Each quote's judgment, found by the quote in the prompt."""

SAME = {"orbital inc": "orbital", "orbital": "orbital", "yes": "yes", "acme": "acme"}
"""Each canonical value's entity, as the fake model groups them."""


class Model:
    """A model answering judgments from `JUDGED` and groupings from `SAME`, counting both."""

    def __init__(self) -> None:
        self.groupings = 0

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case AskLLM(response_schema=schema) if schema is Support:
                text = " ".join(m.content for m in op.messages)
                (quote,) = [quote for quote in JUDGED if quote in text]
                return JUDGED[quote]
            case AskLLM(response_schema=schema) if schema is Grouping:
                self.groupings += 1
                return self.group(" ".join(m.content for m in op.messages))
        raise TypeError(f"the model answers judgments and groupings, not {op!r}")

    def group(self, text: str) -> Grouping:
        """Every listed value, grouped by its entity in `SAME`."""
        entities: dict[str, list[str]] = {}
        for member in (m for group in groups_in(text) for m in group):
            entities.setdefault(SAME[member], []).append(member)
        return Grouping(entities=[Entity(canonical=c, members=m) for c, m in entities.items()])


LISTED = re.compile(r"\[\[ ## data listed ## \]\]\n(.*?)\n\[\[ ## end ## \]\]")


def groups_in(text: str) -> list[list[str]]:
    """Each group's members, as the grouping prompt lists them."""
    return [found.split(", ") for found in LISTED.findall(text)]


def program(_run_id: str) -> Effect[dict[str, Any]]:
    return (yield from reconcile(QUESTION, CELLS, CLAIMS))


EXPECTED = {
    "durable": {"value": "yes", "sources": [A, B]},
    "maintainer": {"value": "orbital", "sources": [A, B]},
}


def test_each_cell_settles_on_the_entity_its_stated_claims_name(backend):
    outcome = run(backend, program, Model())
    assert outcome.snap.result["cells"] == EXPECTED
    assert outcome.snap.result["converged"] == {"durable": True, "maintainer": True}


def test_an_unrelated_mention_and_another_subject_name_no_entity(backend):
    claims = run(backend, program, Model()).snap.result["claims"]
    entities = {c["quote"]: c["entity"] for c in claims}
    assert entities["I recently joined Orbital"] is None
    assert entities["Orbital's logo is in the footer"] is None
    assert entities["Acme maintains Kestrel"] is None
    assert entities["the Deep Space Office runs its fork"] is None
    assert entities["maintained by Orbital Inc."] == entities["Orbital maintains Kestrel"]


def test_merged_spellings_converge_in_the_round_after_they_merge(backend):
    """Durable's one value groups at once; maintainer's two merge in round 1 and hold in 2."""
    model = Model()
    run(backend, program, model)
    assert model.groupings == 1 + 2


class Flipping(Model):
    """A grouping that merges the maintainer's two spellings one round and splits them the next."""

    def group(self, text: str) -> Grouping:
        if ["orbital", "orbital inc"] in groups_in(text):
            parts = [Entity(canonical=v, members=[v]) for v in ("orbital", "orbital inc")]
            return Grouping(entities=parts)
        return super().group(text)


def test_a_grouping_that_never_holds_is_reported_unconverged(backend):
    outcome = run(backend, program, Flipping())
    assert outcome.snap.result["converged"] == {"durable": True, "maintainer": False}


def cells(_run_id: str) -> Effect[dict[str, Any]]:
    return (yield from reconcile(QUESTION, CELLS, CLAIMS))["cells"]


def test_a_crash_after_every_step_converges(backend):
    sweep(
        backend, Shape(spellings={"cells": cells}, domain=Model, answer=lambda: EXPECTED), "cells"
    )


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


def test_the_command_refuses_without_an_openai_key_and_runs_nothing(tmp_path, monkeypatch):
    report = tmp_path / "report.json"
    report.write_text('{"claims": []}')
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    argv = [QUESTION, *(f"{n}={a}" for n, a in CELLS.items()), "--report", str(report)]
    assert research.main(["reconcile", *argv, "--dir", str(tmp_path / "dir")]) == 2
    assert not (tmp_path / "dir").exists()


class Answering(Model):
    """A model whose every grouping is `entities`."""

    def __init__(self, entities: list[Entity]) -> None:
        super().__init__()
        self.entities = entities

    def group(self, text: str) -> Grouping:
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
    ],
    ids=["a name naming a left-out value", "a name that is no value", "an invented member"],
)
def test_a_regrouping_names_each_entity_by_one_of_its_values(backend, entities, regrouped):
    def once(_run_id: str) -> Effect[Any]:
        groups = (("alpha", ("alpha",)), ("beta", ("beta",)))
        return (yield from regroup(QUESTION, "maintainer", "who", groups))

    result = run(backend, once, Answering(entities)).snap.result
    assert tuple((name, tuple(members)) for name, members in result) == regrouped


def test_a_task_queued_by_another_command_is_reconciled_from_what_it_was_asked(tmp_path):
    """A store runs every task queued in it. The task another command queued, asking about the
    maintainer, is answered from its own claims, and this command's from its own."""
    store = tmp_path / "reconcile.db"

    def asked(claims: list[dict[str, Any]]) -> Asked:
        return Asked(
            question=QUESTION,
            cells=CELLS,
            claims=claims,
            rounds=3,
            model="fake",
            dir=str(tmp_path),
        )

    durable, maintainer = asked(CLAIMS[:2]), asked(CLAIMS[2:4])
    queued = SqliteApp(str(store))
    other = queued.spawn("reconcile", dict(maintainer), max_attempts=1)
    queued.close()

    def answer_for(task: Asked, run: str) -> MeteredInterpreter:
        model = Model()

        def answer(op: AskLLM[Any]) -> tuple[Any, Usage]:
            return model.run(op), Usage()

        return MeteredInterpreter(
            llm=lambda op: pytest.fail("asked off the reconciler route"),
            tools=model.run,
            models={RECONCILER: answer},
        )

    mine = reconciled(store, durable, answer_for)
    finished = SqliteApp(str(store))
    theirs = finished.fetch_task_result(other)
    finished.close()
    assert theirs is not None
    assert (mine["cells"], theirs.result["cells"]) == (
        {"durable": EXPECTED["durable"], "maintainer": None},
        {"durable": None, "maintainer": EXPECTED["maintainer"]},
    )


def priced(model: Model, price: float, refused_after: int | None = None) -> MeteredInterpreter:
    """`model` answering the reconciler route at `price` dollars an answer, its cap refusing every
    call after the first `refused_after`."""
    calls = [0]

    def answer(op: AskLLM[Any]) -> tuple[Any, Usage]:
        calls[0] += 1
        if refused_after is not None and calls[0] > refused_after:
            raise TokenBudgetExhausted(refused_after, refused_after, Path("openai-spend"))
        return model.run(op), Usage(cost=price)

    return MeteredInterpreter(
        llm=lambda op: pytest.fail("asked off the reconciler route"),
        tools=model.run,
        models={RECONCILER: answer},
    )


def asking(tmp_path: Path, budget: float = 1.0) -> Asked:
    return Asked(
        question=QUESTION,
        cells=CELLS,
        claims=CLAIMS,
        rounds=3,
        model="fake",
        dir=str(tmp_path),
        budget=budget,
    )


@pytest.mark.parametrize(
    ("budget", "refused_after", "found"),
    [
        (1.0, None, EXPECTED),
        (0.0, None, {"durable": None, "maintainer": None}),
        (1.0, 0, {"durable": None, "maintainer": None}),
        (1 / 128, None, {"durable": EXPECTED["durable"], "maintainer": None}),
    ],
    ids=["unrefused", "refused judging", "capped judging", "refused grouping"],
)
def test_a_reconciling_run_a_budget_refuses_reports_what_it_judged(
    tmp_path, budget, refused_after, found
):
    report = reconciled(
        tmp_path / "reconcile.db",
        asking(tmp_path, budget),
        lambda *_: priced(Model(), 1 / 64, refused_after),
    )
    assert (report["cells"], report["stopped"]) == (
        found,
        "judged" if found == EXPECTED else "budget",
    )


def test_a_reconciling_run_keeps_its_record_without_its_claims(tmp_path):
    reconciled(tmp_path / "reconcile.db", asking(tmp_path), lambda *_: priced(Model(), 0.0), "r")
    run = kept_record(tmp_path, "r")
    assert (run["task"], run["stopped"], run["settled"]) == ("reconcile", "judged", len(CELLS))
    assert run["settings"]["claims"] == len(CLAIMS)


def test_the_reconcile_command_refuses_a_budget_that_is_not_a_finite_amount(tmp_path, monkeypatch):
    report = tmp_path / "report.json"
    report.write_text('{"claims": []}')
    argv = [QUESTION, *(f"{n}={a}" for n, a in CELLS.items()), "--report", str(report)]
    assert research.main(["reconcile", *argv, "--dir", str(tmp_path), "--budget", "-1"]) == 2


def test_the_reconcile_command_s_interpreter_traces_each_judgment_into_its_record(tmp_path):
    usage = SimpleNamespace(
        prompt_tokens=400,
        completion_tokens=100,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
        input_tokens=None,
    )

    def parse(*, response_format: Any, **_: Any) -> Any:
        parsed = (
            Support(supports="yes", value="yes", subject="main", reason="r")
            if response_format is Support
            else Grouping(entities=[])
        )
        message = SimpleNamespace(parsed=parsed)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(parse=parse)))
    reconciled(
        tmp_path / "reconcile.db",
        asking(tmp_path),
        lambda task, run: module.interpreter(tmp_path, "gpt-6-luna", client, session=run),
        "r",
    )
    run = kept_record(tmp_path, "r")
    assert run["ops"]
    assert run["cost"] > 0


def test_after_a_refused_grouping_no_later_cell_is_grouped(tmp_path):
    """A grouping answered from what was kept is not refused by the cap that refused the first
    cell's, so the run stops grouping at the first refusal: each later cell keeps its values
    ungrouped, and the maintainer's spellings stay apart."""
    model, groupings = Model(), [0]

    def answer(op: AskLLM[Any]) -> tuple[Any, Usage]:
        if op.response_schema is Grouping:
            groupings[0] += 1
            if groupings[0] == 1:
                raise TokenBudgetExhausted(1, 1, Path("openai-spend"))
        return model.run(op), Usage()

    interpreter = MeteredInterpreter(
        llm=lambda op: pytest.fail("asked off the reconciler route"),
        tools=model.run,
        models={RECONCILER: answer},
    )
    report = reconciled(tmp_path / "reconcile.db", asking(tmp_path), lambda *_: interpreter)
    assert (report["cells"]["maintainer"], report["converged"]["maintainer"]) == (None, False)
    assert (report["stopped"], groupings[0]) == ("budget", 1)


def test_a_reconciling_task_queued_with_a_setting_it_no_longer_has_fails(tmp_path):
    """A task queued with a setting reconciling does not declare fails rather than running on
    defaults, and this command's own task completes."""
    queued = SqliteApp(str(tmp_path / "reconcile.db"))
    old = queued.spawn("reconcile", {**asking(tmp_path), "dollars": 0.0}, max_attempts=1)
    queued.close()
    mine = reconciled(tmp_path / "reconcile.db", asking(tmp_path), lambda *_: priced(Model(), 0.0))
    finished = SqliteApp(str(tmp_path / "reconcile.db"))
    theirs = finished.fetch_task_result(old)
    finished.close()
    assert theirs is not None
    assert (mine["stopped"], theirs.state) == ("judged", "failed")
