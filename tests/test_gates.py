"""`effective.gates`: a tree's table against the package's gates, and the run it plans."""

import pytest

from effective import gates
from effective.config import configured
from effective.gates import GATES, TableMismatch, commands

EVERY = {gate.name: [] for gate in GATES}


def test_a_row_appends_its_roots_and_an_empty_row_runs_the_default():
    planned = dict(commands(EVERY | {"deps": ["src/app"]}))
    assert planned["deps"][-2:] == ("--deps", "src/app")
    assert planned["layers"][-1] == "--layers"


@pytest.mark.parametrize(
    ("table", "missing", "unknown"),
    [
        ({k: v for k, v in EVERY.items() if k != "ty"}, ("ty",), ()),
        (EVERY | {"black": []}, (), ("black",)),
        ({}, tuple(gate.name for gate in GATES), ()),
    ],
)
def test_a_table_naming_other_gates_is_refused(table, missing, unknown):
    with pytest.raises(TableMismatch) as refused:
        commands(table)
    assert (refused.value.missing, refused.value.unknown) == (missing, unknown)


def test_this_trees_table_names_every_gate():
    assert [name for name, _ in commands(configured("gates"))] == [gate.name for gate in GATES]


def test_a_dry_run_prints_each_command_and_runs_none(monkeypatch, capsys):
    monkeypatch.setattr(gates.subprocess, "run", pytest.fail)
    assert gates.main(["--dry-run"]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed == [" ".join(command) for _, command in commands(configured("gates"))]


def test_a_mismatched_table_stops_the_run_before_any_gate(monkeypatch, capsys):
    monkeypatch.setattr(gates, "configured", lambda name: {"ruff": []})
    monkeypatch.setattr(gates.subprocess, "run", pytest.fail)
    assert gates.main([]) == 2
    assert "missing: ty" in capsys.readouterr().err


def test_a_failed_gate_fails_the_run_and_the_rest_still_run(monkeypatch, capsys):
    ran: list[str] = []

    class Done:
        def __init__(self, command):
            ran.append(command)
            self.returncode = 1 if "--deps" in command else 0

    monkeypatch.setattr(gates.subprocess, "run", Done)
    assert gates.main([]) == 1
    assert ran == [command for _, command in commands(configured("gates"))]
    assert capsys.readouterr().err == "gate failed: deps\n"
