"""The on-disk token budget: a reservation admits a call and holds its estimate until settled.

The interleaving rows run every order of three callers' two steps, one step at a time, against a
real ledger with a limit of 10, with no threads and no clock. A step is atomic: `reserve` reads
the total and appends under one lock, and the threaded row checks that it is. So the orders of
the steps are every behavior these two-step callers can show.

| protocol             | each call: estimate, spend | the most the ledger holds, over every order |
|----------------------|----------------------------|---------------------------------------------|
| reserve, then settle | 5, 5                       | 10, the limit                               |
| reserve, then settle | 5, 7                       | 14: the limit and two calls' excess         |
| reserve, then settle | 0, 7                       | 21: a reservation of 0 holds nothing        |
| check, then add      | 5, 5                       | 15, past the limit                          |
"""

import itertools
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from effective.spend import NegativeTokens, SettledTwice, TokenBudget, TokenBudgetExhausted


@pytest.mark.parametrize(
    ("spent", "estimate", "admitted"),
    [(0, 10, True), (5, 5, True), (5, 6, False), (9, 0, True), (10, 0, False)],
    ids=["room", "exactly full", "past the limit", "unknown cost below", "unknown cost at"],
)
def test_a_reservation_is_admitted_while_the_estimate_fits_under_the_limit(
    tmp_path: Path, spent: int, estimate: int, admitted: bool
):
    budget = TokenBudget(tmp_path / "ledger", 10)
    budget.add(spent)
    if admitted:
        budget.reserve(estimate)
        assert budget.spent == spent + estimate
    else:
        with pytest.raises(TokenBudgetExhausted):
            budget.reserve(estimate)
        assert budget.spent == spent


def test_concurrent_reservations_admit_only_what_the_limit_holds(tmp_path: Path):
    budget = TokenBudget(tmp_path / "ledger", 3)
    start = threading.Barrier(16)
    admitted: list[bool] = []

    def one() -> None:
        start.wait()
        try:
            budget.reserve(1)
        except TokenBudgetExhausted:
            admitted.append(False)
        else:
            admitted.append(True)

    workers = [threading.Thread(target=one) for _ in range(16)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    assert sorted(admitted) == [False] * 13 + [True] * 3
    assert budget.spent == 3


@pytest.mark.parametrize(("spent", "total"), [(3, 3), (25, 25), (None, 10)])
def test_settling_replaces_the_estimate_with_the_spend_and_an_unsettled_call_keeps_it(
    tmp_path: Path, spent: int | None, total: int
):
    budget = TokenBudget(tmp_path / "ledger", 100)
    reserved = budget.reserve(10)
    if spent is not None:
        reserved.settle(spent)
    assert budget.spent == total


@dataclass
class Caller:
    """One call against the budget: `estimate` reserved, `spent` its actual spend."""

    estimate: int
    spent: int
    admitted: bool = False


def interleavings(lengths: list[int]) -> Iterator[tuple[int, ...]]:
    """Every order of the callers' steps: a sequence naming, at each step, the caller that moves,
    each caller `i` appearing `lengths[i]` times."""
    moves = [i for i, n in enumerate(lengths) for _ in range(n)]
    yield from sorted(set(itertools.permutations(moves)))


def reserving(budget: TokenBudget, caller: Caller) -> list[Callable[[], None]]:
    """Reserve, then settle: the protocol the searchers and model callers use."""
    held: list = []

    def reserve() -> None:
        try:
            held.append(budget.reserve(caller.estimate))
        except TokenBudgetExhausted:
            return
        caller.admitted = True

    def settle() -> None:
        if held:
            held.pop().settle(caller.spent)

    return [reserve, settle]


def checking(budget: TokenBudget, caller: Caller) -> list[Callable[[], None]]:
    """Check, then add once the call returns: the protocol `reserve` replaced."""

    def check() -> None:
        try:
            budget.check()
        except TokenBudgetExhausted:
            return
        caller.admitted = True

    def add() -> None:
        if caller.admitted:
            budget.add(caller.spent)

    return [check, add]


def most_held(
    tmp_path: Path,
    protocol: Callable[[TokenBudget, Caller], list[Callable[[], None]]],
    calls: list[tuple[int, int]],
    limit: int,
) -> tuple[int, set[int]]:
    """The most the ledger held after any step of any interleaving, and how many calls were
    admitted in each interleaving."""
    most, admitted = 0, set()
    for n, order in enumerate(interleavings([2] * len(calls))):
        budget = TokenBudget(tmp_path / f"ledger-{n}", limit)
        callers = [Caller(estimate, spent) for estimate, spent in calls]
        steps = [iter(protocol(budget, caller)) for caller in callers]
        for who in order:
            next(steps[who])()
            most = max(most, budget.spent)
        admitted.add(sum(caller.admitted for caller in callers))
    return most, admitted


@pytest.mark.parametrize(
    ("protocol", "calls", "most", "admitted"),
    [
        (reserving, [(5, 5)] * 3, 10, {2}),
        (reserving, [(5, 7)] * 3, 14, {1, 2}),
        (reserving, [(0, 7)] * 3, 21, {2, 3}),
        (checking, [(5, 5)] * 3, 15, {2, 3}),
    ],
    ids=["reserve, exact", "reserve, spend past estimate", "reserve, no estimate", "check, add"],
)
def test_every_interleaving_of_three_callers_holds_the_ledger_to_its_bound(
    tmp_path: Path, protocol, calls, most, admitted
):
    assert most_held(tmp_path, protocol, calls, limit=10) == (most, admitted)


@pytest.mark.parametrize(
    ("misuse", "held"),
    [
        (lambda budget: budget.reserve(-1), 0),
        (lambda budget: budget.reserve(5).settle(-1), 5),
    ],
    ids=["negative estimate", "negative spend: the estimate stays held"],
)
def test_tokens_below_zero_are_refused_before_the_ledger_changes(tmp_path: Path, misuse, held):
    budget = TokenBudget(tmp_path / "ledger", 10)
    with pytest.raises(NegativeTokens):
        misuse(budget)
    assert budget.spent == held


def test_a_reservation_settles_once(tmp_path: Path):
    budget = TokenBudget(tmp_path / "ledger", 100)
    reserved = budget.reserve(100)
    reserved.settle(0)
    with pytest.raises(SettledTwice):
        reserved.settle(0)
    assert budget.spent == 0


def test_a_settlement_whose_write_fails_can_be_made_again(tmp_path: Path, monkeypatch):
    budget = TokenBudget(tmp_path / "ledger", 100)
    reserved = budget.reserve(10)
    written = TokenBudget.add

    def fails(self: TokenBudget, tokens: int) -> None:
        monkeypatch.setattr(TokenBudget, "add", written)
        raise OSError("disk full")

    monkeypatch.setattr(TokenBudget, "add", fails)
    with pytest.raises(OSError, match="disk full"):
        reserved.settle(4)
    reserved.settle(4)
    assert budget.spent == 4
