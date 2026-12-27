"""The firm's runs told as stories: each part of the work says what it does, why, and what came of
it, from the record alone."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from effective import operating, runread, story, storyread
from effective.keys import Key
from effective.operating import Answer
from examples.agentfirm.deployment import CONFIG, deployment, deployment_config, production
from examples.agentfirm.erp.odoo import OdooErp
from examples.agentfirm.erp.port import PostMemo
from examples.agentfirm.operate import requested

pytestmark = pytest.mark.spine

FIRM = """\
books: {{kind: scripted, at: {root}/books.json}}
telemetry:
  sink: {{kind: otlp-jsonl, at: {root}/spans.jsonl, content: false}}
approvers:
  - {{name: controller, limit: 50000}}
"""


def steps(parts: Any) -> Iterator[story.StoryStep]:
    """Every step of a story, in order, each before the steps inside it."""
    for part in parts:
        if isinstance(part, story.StoryStep):
            yield part
            yield from steps(part.parts)


def unsaid(parts: Any) -> list[str]:
    """What the workflow asked of a model, a person, or an outside system in no step of the story.
    A claimant's call reaches nothing: it answers with the key it was called under."""
    loose = [part.stored() for part in parts if isinstance(part, Key)]
    return [
        key
        for key in loose
        if "tool:claimant" not in key and ("step;" in key or "approval-" in key)
    ]


def told(case: str, answers: list[Answer], root: Path, monkeypatch: Any) -> dict[str, list[Any]]:
    """The stories of the runs that settle `case`, by workflow, each request answered in turn."""
    (root / "firm.yaml").write_text(FIRM.format(root=root))
    monkeypatch.setenv(CONFIG, str(root / "firm.yaml"))
    url = str(root / "firm.db")
    operating.start_runs(url, production, [requested(url, case, deployment_config())])
    operating.work(url, production, until_empty=True)
    for answer in answers:
        operating.decide(url, operating.approvals(url), answer, by="controller")
        operating.work(url, production, until_empty=True)
    stories: dict[str, list[Any]] = {}
    with runread.opened(url) as reads:
        for run in reversed(reads.runs()):
            reading = storyread.reading(reads, production, run.task_id)
            stories.setdefault(run.task_name, []).append(reading.parts)
    return stories


def said(parts: Any) -> list[tuple[str, str | None, str]]:
    """The steps at the top of a story with an outcome: the words, the standing, the outcome."""
    return [
        (part.does, part.outcome.standing, part.outcome.text)
        for part in parts
        if isinstance(part, story.StoryStep) and part.outcome is not None
    ]


@pytest.mark.parametrize(
    ("case", "answers"),
    [
        ("sla-cap", ["approve", "approve"]),
        ("sla-cap", ["reject", "reject"]),
        ("discount", []),
        ("clean", []),
    ],
    ids=["approved, then written off", "both refused", "discount", "paid in full"],
)
def test_a_step_covers_all_a_run_asks_of_others_and_says_what_came_of_it(
    case, answers, tmp_path, monkeypatch
):
    for name, stories in told(case, answers, tmp_path, monkeypatch).items():
        for parts in stories:
            assert unsaid(parts) == [], name
            untold = [one.does for one in steps(parts) if one.ended == "done" and one.error]
            assert untold == [], name


def test_the_overclaim_is_told_from_what_was_claimed_to_what_the_books_show(tmp_path, monkeypatch):
    stories = told("sla-cap", ["approve"], tmp_path, monkeypatch)
    (settled,) = stories["resolve"]
    assert said(settled) == [
        ("Read the firm's rules", "checked", "The firm had adopted no rule"),
        ("Open the settlement", "claimed", "bob claims $30,000 of $100,000"),
        ("Apply the customer's payment", "confirmed", "$70,000 applied to INV-BOB-2026-09"),
        (
            "Read from the books what is still owed",
            "confirmed",
            "$30,000 is owed on INV-BOB-2026-09",
        ),
        ("Keep someone on what is owed", "confirmed", "A collector watches INV-BOB-2026-09"),
        (
            "Propose how to resolve the difference",
            "claimed",
            "Proposed a credit of $30,000, citing MSA-BOB, CRM-BOB-0926, and TCK-BOB-914",
        ),
        (
            "Review the credit against the contract",
            "checked",
            "Recommended a credit of $12,000: 5.1 and 5.2: 25% and 5% of the $40,000 covered fee, "
            "not 30% of the whole fee",
        ),
        (
            "Grant what the contract allows",
            "confirmed",
            "$12,000 credited, of the $30,000 claimed",
        ),
        (
            "Read from the books what is still owed",
            "confirmed",
            "$18,000 is owed on INV-BOB-2026-09",
        ),
        ("Leave word for the customer", "confirmed", "A notice waits to be sent"),
        ("Keep someone on what is owed", "confirmed", "A collector watches INV-BOB-2026-09"),
        (
            "Close the settlement",
            "confirmed",
            "INV-BOB-2026-09 is closed as settled, with $18,000 still owed",
        ),
    ]
    (granted,) = (one for one in steps(settled) if one.does.startswith("Grant"))
    assert said(granted.parts) == [
        (
            "Work out the credit from the contract",
            "checked",
            "The contract grants $12,000, 30% of the $40,000 it covers",
        ),
        (
            "Get the credit approved and on record",
            "confirmed",
            "$12,000 for bob is on the firm's record",
        ),
        (
            "Post the credit to the books",
            "confirmed",
            "$12,000 posted as entry 13 and applied to INV-BOB-2026-09",
        ),
    ]


def test_a_credit_turned_down_says_so_and_leaves_the_whole_debt(tmp_path, monkeypatch):
    stories = told("sla-cap", ["reject"], tmp_path, monkeypatch)
    (settled,) = stories["resolve"]
    by_words = {one.does: one for one in steps(settled)}
    asked = by_words["Get the credit approved and on record"]
    assert (asked.ended, asked.outcome) == ("raised", None)
    granted = by_words["Grant what the contract allows"].outcome
    assert granted is not None
    assert granted.standing == "refused"
    assert "Post the credit to the books" not in by_words
    owed = by_words["Read from the books what is still owed"].outcome
    assert owed is not None
    assert owed.holds == {
        "the books": "$30,000 owed",
        "the firm's record": "open",
    }


def test_a_credit_whose_answer_was_lost_is_posted_once_and_the_story_says_where_it_stopped(
    tmp_path, monkeypatch
):
    performed = OdooErp.perform
    lost: list[str] = []

    def perform(self: OdooErp, op: Any, key: str) -> Any:
        landed = performed(self, op, key)
        if isinstance(op, PostMemo) and not lost:
            lost.append(key)
            raise ConnectionError("the books accepted, and the answer was lost")
        return landed

    monkeypatch.setattr(OdooErp, "perform", perform)
    told("sla-cap", ["approve"], tmp_path, monkeypatch)
    url = str(tmp_path / "firm.db")
    (run,) = [one for one in runread.runs(url) if one.task_name == "resolve"]

    def viewed(view: storyread.StoryView) -> list[Any]:
        source = deployment().telemetry.source()
        found = storyread.told(url, production, run.task_id, view=view, spans=source)
        assert found is not None
        return found[1:]

    (stopped,) = viewed("issues")
    assert (stopped.step, stopped.standing) == ("Post the credit to the books", "confirmed")
    assert [one.after for one in stopped.resumed] == ["a stop"]
    assert (stopped.resumed[0].read_back > 0, stopped.called_again) == (True, 1)
    marked = {one.step: [r.after for r in one.resumed] for one in viewed("story") if one.resumed}
    assert marked == {
        "Get the credit approved and on record": ["a wait"],
        "Post the credit to the books": ["a stop"],
    }
    assert not any(one.stopped or one.called_again for one in viewed("happy-path"))
