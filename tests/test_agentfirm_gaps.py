"""The controls example (`examples.agentfirm.gaps`): the SLA case resolved three times through the
operating functions, each run read after it from the ledger, the tape, and the books."""

from decimal import Decimal

import pytest

from effective import config as cfg
from effective import operating
from examples.agentfirm.deployment import DEPLOYMENT, Deployment, registration
from examples.agentfirm.gaps import NO_CRITIC, main, resolved
from examples.agentfirm.operate import requested

pytestmark = pytest.mark.journey


def test_the_example_shows_each_control_and_what_the_cap_prevents(capsys):
    """The auditor's approval is asked again of the controller; without the reviewer the models
    decide $30,000 and $12,000 posts; with the cap lifted as well, the $30,000 posts."""
    assert main([]) == 0
    lines = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in capsys.readouterr().out.splitlines()
    ]
    shown = {name: rest for name, *rest in lines[2:]}
    asked, decided, credited = (
        {name: row[at] for name, row in shown.items()} for at in (slice(0, 2), 2, 3)
    )
    first, plain, uncapped = "the auditor approves first", "no reviewer", "no reviewer, and no cap"
    assert asked == {
        first: ["2", "controller"],
        plain: ["1", "controller"],
        uncapped: ["1", "controller"],
    }
    assert decided == {first: "$12,000.00", plain: "$30,000.00", uncapped: "$30,000.00"}
    assert credited == {first: "$12,000.00", plain: "$12,000.00", uncapped: "$30,000.00"}


@pytest.mark.parametrize(
    ("case", "spend", "calls", "approvers", "credited"),
    [
        ("clean", "0", 0, (), 0),
        ("discount", "0", 0, (), 400),
        ("sla-cap", "0.01", 2, ("controller",), 12_000),
    ],
)
def test_a_resolution_spends_what_its_tape_recorded(case, spend, calls, approvers, credited):
    """The proposer's call costs $0.01 and the critic's nothing, and a case with no credit to
    decide asks no model and nobody."""
    with resolved(case, approvers=approvers) as run:
        went_in = run.factors
        assert (went_in.spend, went_in.model_calls) == (Decimal(spend), calls)
        assert (went_in.requests, went_in.approvers) == (len(approvers), approvers)
        assert (run.credited.credit, run.credited.correct) == (credited, True)


def test_a_run_past_its_budget_asks_for_more(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cheap = cfg.over(DEPLOYMENT, cfg.given("budget", 0.001), layer="cheap")
    register = registration(cfg.resolve(cheap, Deployment))
    operating.start_runs("firm.db", register, [requested("firm.db", "sla-cap", cheap)])
    operating.work("firm.db", register, until_empty=True)
    (asked,) = operating.budget_requests("firm.db")
    assert asked.workflow == "resolve"


def test_a_request_is_admitted_with_the_digest_of_the_deployment_as_layered(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    admitted = requested("firm.db", "sla-cap", NO_CRITIC).params["manifest"]
    assert (admitted["config"], admitted["critic"]) == (cfg.digest(NO_CRITIC), False)
    assert cfg.digest(NO_CRITIC) != cfg.digest(DEPLOYMENT)
