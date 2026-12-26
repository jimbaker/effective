"""`_sweeps` samples a costly sweep's crashes where `just test` asks for it, and nowhere else."""

from itertools import combinations
from types import SimpleNamespace
from typing import Any

import pytest
from _conformance import Fault, FaultCtx, FaultInjected, FaultPosition
from _sweeps import SAMPLE, crash_class, crash_points, some_pairs
from test_fault_ctx import _Store

BEFORE, AFTER = FaultPosition.BEFORE_OP, FaultPosition.AFTER_THUNK
OPS = ("step;tool:a", "settled:1", "step;tool:a#2", "step;tool:b", "settled:2")
"""Two steps of one class, one of another, and two settles, which `AFTER_THUNK` does not count."""


@pytest.mark.parametrize(
    ("one", "other", "alike"),
    [
        ("ledger-read;paid:INV-1", "ledger-read;paid:INV-2", True),
        ("ledger-read;paid:INV-1", "ledger;paid:INV-1", False),
        ("step;tool:statement", "step;tool:statement#2", True),
        ("step;tool:statement", "step;tool:claimant", False),
        ("step;judge:lead", "step;judge:page", False),
        ("gather:0,0;step;tool:a", "gather:0,1;step;tool:a", True),
        ("gather:0,0;step;tool:a", "step;tool:a", False),
        ("peek:reply:1", "peek:reply:2", True),
        ("peek:reply:1", "peek:approval:1", False),
        ("peek:reply:1", "repark:reply:1", False),
    ],
)
def test_a_class_is_an_ops_name_without_the_record_it_is_about(one, other, alike):
    assert (crash_class(one) == crash_class(other)) is alike


def _walked(fault: Fault) -> str | None:
    """Drive `OPS` through the crash instrument, and give the op the fault crashed."""
    ctx = FaultCtx(_Store(), fault)
    for name in OPS:
        try:
            if name.startswith("settled"):
                ctx.settle(name, name)
            else:
                ctx.step(name, lambda name=name: name)
        except FaultInjected:
            return name
    return None


@pytest.mark.parametrize(
    ("engine", "sample", "position", "crashed"),
    [
        ("postgres", "1", BEFORE, ["step;tool:a", "settled:1", "step;tool:b"]),
        ("postgres", "1", AFTER, ["step;tool:a", "step;tool:b"]),
        ("postgres", None, BEFORE, list(OPS)),
        ("sqlite", "1", BEFORE, list(OPS)),
    ],
)
def test_a_sampled_sweep_crashes_the_first_op_of_each_class(
    monkeypatch, engine, sample, position, crashed
):
    monkeypatch.delenv(SAMPLE, raising=False)
    if sample is not None:
        monkeypatch.setenv(SAMPLE, sample)
    unarmed = Fault(position=position)
    assert _walked(unarmed) is None
    points = crash_points(SimpleNamespace(name=engine), unarmed)
    assert [_walked(fault) for _k, fault in points] == crashed


class _Mail(_Store):
    """A store whose second wait is answered between its two checks, and whose first is not."""

    def __init__(self) -> None:
        super().__init__()
        self.checked: list[tuple[str, bool]] = []

    def peek_event(self, name: str) -> tuple[bool, Any]:
        found = (name, False) in self.checked
        self.checked.append((name, found))
        return found, "yes" if found else None


def _checked(fault: Fault) -> tuple[str, bool] | None:
    """Check two waits of one class, the second again, and give the check the fault crashed: its
    wait, and whether an answer was there."""
    store = _Mail()
    ctx = FaultCtx(store, fault)
    for name in ("reply:1", "reply:2", "reply:2"):
        try:
            ctx.peek_event(name)
        except FaultInjected:
            return name, store.peek_event(name)[0]
    return None


def test_a_wait_is_crashed_when_it_finds_nothing_and_when_it_finds_an_answer(monkeypatch):
    monkeypatch.setenv(SAMPLE, "1")
    unarmed = Fault()
    assert _checked(unarmed) is None
    points = crash_points(SimpleNamespace(name="postgres"), unarmed)
    assert [_checked(fault) for _k, fault in points] == [("reply:1", False), ("reply:2", True)]


def test_a_run_that_crashed_names_no_ops():
    fault = Fault(1)
    assert _walked(fault) == OPS[0]
    assert _walked(fault) is None
    assert fault.reached == []


def test_a_pair_in_two_branches_leaves_the_same_two_ops_in_sequence_to_be_crashed(monkeypatch):
    """Two branches' ops never crash in two attempts, and two rounds' ops do."""
    monkeypatch.setenv(SAMPLE, "1")
    names = [
        "round:0;gather:0,0;step;tool:a",
        "round:0;gather:0,1;step;tool:a",
        "round:1;gather:0,0;step;tool:a",
        "round:1;gather:0,1;step;tool:a",
    ]
    chosen = list(some_pairs(SimpleNamespace(name="postgres"))(combinations(names, 2)))
    assert chosen == [(names[0], names[1]), (names[0], names[2])]
