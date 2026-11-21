"""A token budget kept on disk, so a cap binds across runs and is checked before each call.

The ledger is append-only, one signed integer per line, summed. A call is admitted by `reserve`,
which reads the total and appends the call's estimate under one exclusive lock, so concurrent
callers in threads or processes each see the others' reservations. After the call, `settle`
appends the difference between what it spent and the estimate.

| a call's cost is known  | the cap holds                                                     |
|-------------------------|-------------------------------------------------------------------|
| before it is sent       | exactly: a search's estimate is its cost                          |
| only after it returns   | to within the spend past their estimates of the calls run at once |

A call interrupted between `reserve` and `settle` leaves its estimate on the ledger: its charge
is uncertain, and the ledger counts it. A call reserving 0 holds nothing while it runs, so any
number of such calls admitted at once pass. `check` admits on the total alone and `add` records
a spend after the call, so callers that check before any of them adds each pass.
"""

import fcntl
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO


class TokenBudgetExhausted(RuntimeError):
    """A call was refused before it was made: the ledger at `ledger` held `spent` of `limit`."""

    def __init__(self, spent: int, limit: int, ledger: Path) -> None:
        super().__init__(spent, limit, ledger)
        self.spent, self.limit, self.ledger = spent, limit, ledger

    def __str__(self) -> str:
        return f"{self.spent} of {self.limit} tokens spent ({self.ledger})"


class NegativeTokens(ValueError):
    """An estimate or a spend below zero, which would put credit on the ledger."""

    def __init__(self, what: str, tokens: int) -> None:
        super().__init__(what, tokens)
        self.what, self.tokens = what, tokens

    def __str__(self) -> str:
        return f"a {self.what} of {self.tokens} tokens; tokens are 0 or more"


class SettledTwice(RuntimeError):
    """A reservation settled a second time, which would correct its estimate twice."""

    def __init__(self, ledger: Path) -> None:
        super().__init__(ledger)
        self.ledger = ledger

    def __str__(self) -> str:
        return f"a reservation on {self.ledger} is already settled"


@dataclass
class Reservation:
    """An admitted call's `estimate`, on `budget`'s ledger until `settle` corrects it, once."""

    budget: TokenBudget
    estimate: int
    settled: bool = False

    def settle(self, spent: int) -> None:
        """Record that the call spent `spent`: the ledger gains `spent - estimate`, which is
        negative when the call spent less than it reserved."""
        if spent < 0:
            raise NegativeTokens("spend", spent)
        if self.settled:
            raise SettledTwice(self.budget.ledger)
        if spent != self.estimate:
            self.budget.add(spent - self.estimate)
        self.settled = True


@dataclass(frozen=True)
class TokenBudget:
    """Tokens spent on one channel, against `limit`, recorded in `ledger`."""

    ledger: Path
    limit: int

    @property
    def spent(self) -> int:
        if not self.ledger.exists():
            return 0
        with self.ledger.open() as lines:
            fcntl.flock(lines, fcntl.LOCK_SH)
            return sum(int(line) for line in lines if line.strip())

    def check(self) -> None:
        if (spent := self.spent) >= self.limit:
            raise TokenBudgetExhausted(spent, self.limit, self.ledger)

    def reserve(self, estimate: int) -> Reservation:
        """Admit a call estimated at `estimate`, or refuse it: refused when the total has reached
        the limit, or when the estimate would take it past."""
        if estimate < 0:
            raise NegativeTokens("estimate", estimate)
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a+") as lines:
            fcntl.flock(lines, fcntl.LOCK_EX)
            lines.seek(0)
            total = sum(int(line) for line in lines if line.strip())
            if total >= self.limit or total + estimate > self.limit:
                raise TokenBudgetExhausted(total, self.limit, self.ledger)
            _append(lines, estimate)
        return Reservation(self, estimate)

    def add(self, tokens: int) -> None:
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a") as lines:
            fcntl.flock(lines, fcntl.LOCK_EX)
            _append(lines, tokens)


def _append(lines: TextIO, tokens: int) -> None:
    """One line of the ledger, written while its exclusive lock is held."""
    print(tokens, file=lines)
