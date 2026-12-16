"""The firm stood up by a config: the command line's flags are layers over `FIRM`, the run admits
the layered config's digest, and the critic is a value the config sets."""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal

import pytest

from effective.config.combinator import Conflict, digest, given, history, over, union
from effective.config.secrets import SecretRef
from examples.agentfirm.__main__ import (
    FIRM,
    MAIN,
    NO_CRITIC,
    FirmConfig,
    admits,
    main,
    resolved,
    settle,
)
from examples.agentfirm.cases import CASES
from examples.agentfirm.knowledge import NO_RULES, Pinned

pytestmark = pytest.mark.journey

PINNED = Pinned(height=0, digest=NO_RULES.digest)


def printed(capsys, argv: list[str]) -> dict[str, list[list[str]]]:
    code = main(argv)
    out = capsys.readouterr()
    lines: dict[str, list[list[str]]] = {}
    for line in filter(str.strip, out.out.splitlines()):
        head, *rest = line.split()
        lines.setdefault(head, []).append(rest)
    return {"code": [[str(code)]], "err": [[out.err.strip()]], **lines}


@pytest.mark.parametrize(
    ("argv", "decided"), [(["sla-cap"], "1200000"), (["sla-cap", "--no-critic"], "3000000")]
)
def test_the_critic_is_a_value_the_command_line_sets(capsys, argv, decided):
    """The critic changes what the models decide, which the approver reads; the contract fixes
    the credit, $12,000 of the $30,000 deducted, either way."""
    lines = printed(capsys, argv)
    memos = [amount for kind, amount in lines["entry:"] if kind == "credit-memo"]
    (asked,) = lines["asked:"]
    assert f"'decided': '{decided}'," in " ".join(asked)
    assert (memos, lines["owed:"][0][0]) == (["12000.00"], "18000.00")


def test_the_run_admits_the_layered_configs_digest():
    manifest = admits(CASES["sla-cap"], MAIN, NO_CRITIC)(PINNED)
    assert (manifest.config, manifest.critic) == (digest(NO_CRITIC), False)
    assert digest(NO_CRITIC) != digest(FIRM)


def test_the_budget_and_models_reach_the_manifest():
    cheap = over(FIRM, given("budget", 0.5), layer="cli")
    manifest = admits(CASES["sla-cap"], MAIN, cheap)(PINNED)
    assert manifest.budget == Decimal("0.5")
    assert manifest.models == {"proposer": "scripted", "critic": "scripted"}


def test_config_show_prints_the_password_as_its_reference(capsys):
    lines = printed(capsys, ["config", "show", "discount", "--odoo"])
    assert lines["code"] == [["0"]]
    cells = [[cell.strip() for cell in " ".join(row).split("|")] for row in lines["|"]]
    rows = {row[0]: row for row in cells if row[0].startswith("`")}
    assert rows["`erp`"][2] == "cli"
    assert rows["`odoo.password`"][1] == '`{"scope": "firm", "name": "odoo", "purpose": "erp"}`'


def test_a_case_the_script_does_not_hold_is_refused(capsys):
    lines = printed(capsys, ["nosuch"])
    assert lines["code"] == [["2"]]
    assert "is not one of clean, discount, sla-cap" in lines["err"][0][0]


def test_two_layers_that_disagree_conflict_and_a_layer_records_itself():
    with pytest.raises(Conflict):
        union(FIRM, given("critic", False))
    assert history(NO_CRITIC, "critic") == ("no-critic",)


def test_the_config_names_the_odoo_password_and_holds_no_credential():
    password = resolved(FIRM).odoo.password
    assert password == SecretRef(scope="firm", name="odoo", purpose="erp")
    assert isinstance(resolved(FIRM), FirmConfig)


def spawned(db_dir) -> dict:
    with closing(sqlite3.connect(db_dir / "firm.db")) as conn:
        (params,) = conn.execute("SELECT params FROM tasks").fetchone()
    return json.loads(params)["manifest"]


@pytest.mark.parametrize("config", [FIRM, NO_CRITIC], ids=["the base", "a layer"])
def test_the_run_spawns_with_the_digest_of_the_config_it_ran(capsys, tmp_path, config):
    settle(config, kept_in=tmp_path)
    manifest = spawned(tmp_path)
    assert (manifest["config"], manifest["critic"]) == (digest(config), resolved(config).critic)


def test_the_configured_approvers_are_the_ones_the_gate_admits(capsys):
    lines = printed(capsys, ["sla-cap", "--approvers", "reviewer"])
    assert [line[-1] for line in lines["approved:"]] == ["reviewer"]
    assert lines["owed:"][0][0] == "18000.00"


def test_a_budget_the_run_exceeds_stops_it(capsys):
    with pytest.raises(RuntimeError, match="the run ended"):
        main(["sla-cap", "--budget", "0.001"])


def test_a_model_the_script_cannot_run_is_refused(capsys):
    lines = printed(capsys, ["sla-cap", "--models.critic", "gpt"])
    assert lines["code"] == [["2"]]
    assert "models.critic" in lines["err"][0][0]


def test_admitting_a_case_alone_records_the_config_of_that_case():
    manifest = admits(CASES["clean"], MAIN)(PINNED)
    assert manifest.config == digest(over(FIRM, given("case", "clean"), layer="case"))


def test_a_config_for_another_case_is_refused():
    with pytest.raises(ValueError, match="sla-cap"):
        admits(CASES["clean"], MAIN, FIRM)
