"""The AR firm's runnable example, end to end on embedded SQLite and the scripted Odoo.

Expectations are computed from each case: the memo is what its terms grant, an SLA credit is
asked of the controller, and the invoice owes the gap less the memo, which the settlement applies.
"""

import json
import re
import sqlite3
import sys
from contextlib import closing
from decimal import Decimal

import pytest

from effective import RecordedFormat
from effective.checkpoints import read_sqlite_conn
from effective.cost import NEWEST_FORMAT
from effective.ledgerread import sqlite_payloads
from examples.agent_firm.__main__ import (
    CONTROLLER,
    CRITIQUES,
    MAIN,
    admits,
    main,
    run,
    scripted_firm,
)
from examples.agent_firm.cases import CASES
from examples.agent_firm.factors import factors
from examples.agent_firm.gaps import REVIEWER, UNCAPPED
from examples.agent_firm.gaps import main as gaps
from examples.agent_firm.world import scripted

pytestmark = pytest.mark.journey


def _printed(capsys, monkeypatch, case: str) -> list[list[str]]:
    monkeypatch.setattr(sys, "argv", ["examples.agent_firm", case])
    main()
    return [line.split() for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_example_resolves_each_case(capsys, monkeypatch, name):
    case = CASES[name]
    lines = _printed(capsys, monkeypatch, name)
    entries = [line[1:] for line in lines if line[0] == "entry:"]
    memos = [Decimal(amount) for kind, amount in entries if kind == "credit-memo"]
    approvals = [line[-1] for line in lines if line[0] == "approved:"]
    asked = [line for line in lines if line[0] == "asked:"]
    (owed,) = [Decimal(line[1]) for line in lines if line[0] == "owed:"]
    critique = CRITIQUES.get(name)
    assert memos == ([critique.credit] if critique else [])
    assert case.terms is not None
    asked_of = [str(CONTROLLER)] if case.terms.sla is not None else []
    assert approvals == asked_of
    assert len(asked) == len(approvals)
    amounts = [
        Decimal(m) for line in asked for m in re.findall(r"'amount': '([0-9.]+)'", " ".join(line))
    ]
    expected = [critique.credit * 100 for _ in asked_of] if critique else []
    assert amounts == expected
    assert owed == case.gap - (critique.credit if critique else 0)


def test_the_gaps_example_parks_a_reviewers_approval_and_credits_what_the_contract_grants(
    capsys,
):
    """A reviewer's approval parks again for the controller's; a critique recommending the whole
    $30,000 reaches the approver as the models' decision, and the $12,000 the contract grants is
    what posts."""
    gaps()
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    rulers = [line[-1] for line in lines if line[0] == "approved:"]
    asked = [" ".join(line) for line in lines if line[0] == "asked:"]
    decided = [re.findall(r"'decided': '([0-9]+)'", ask) for ask in asked]
    credited = [Decimal(line[1]) for line in lines if line[0] == "scored:"]
    assert rulers == [str(REVIEWER), str(CONTROLLER), str(CONTROLLER)]
    assert len(asked) == len(rulers), "each approval was asked for, the reviewer's asked again"
    granted = CRITIQUES["sla-cap"].credit
    assert decided[-1] == [str(int(UNCAPPED.credit * 100))]
    assert credited == [granted, granted]


@pytest.mark.parametrize(
    ("name", "spend", "calls", "rulers"),
    [("clean", "0", 0, ()), ("discount", "0", 0, ()), ("sla-cap", "0.01", 2, (str(CONTROLLER),))],
)
def test_the_examples_own_run_spends_what_its_tape_recorded(tmp_path, name, spend, calls, rulers):
    """The proposer's call costs $0.01 and the critic's nothing, and a case with no credit to
    decide asks no model, so the spend in the run's factors, projected from its own database, is
    what its tape recorded."""
    case, db = CASES[name], tmp_path / "firm.db"
    run(
        admits(case, MAIN),
        scripted_firm(case, scripted(), lambda args: {"ok": True}),
        MAIN.books,
        db,
    )
    with closing(sqlite3.connect(db)) as conn:
        task_id, raw = conn.execute(
            "SELECT task_id, params FROM tasks WHERE name = 'resolve'"
        ).fetchone()
        params = json.loads(raw)
        tape = {
            checkpoint.key: checkpoint.state
            for checkpoint in read_sqlite_conn(conn, task_id, exclude=())
        }
        recorded = factors(params, sqlite_payloads(conn, str(task_id)), tape)
    marked = RecordedFormat.from_params(params)
    assert (recorded.spend, recorded.model_calls, marked) == (
        Decimal(spend),
        calls,
        NEWEST_FORMAT,
    )
    assert (recorded.asks, recorded.rulers) == (len(rulers), rulers)
