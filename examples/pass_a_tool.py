"""Pass a tool what can be read more than once: `docs/effective-101.md` §3.1.

Run it with `uv run python examples/pass_a_tool.py`. A tool call's arguments are read by an
approver's gate, the approval's digest, the tool, and any retry, so a call that holds an iterator
is refused where the workflow makes it. The page shows each workflow's call and the refusal.
"""

import textwrap
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

from effective import Effect, RecordingHandler, call_tool
from effective.refusals import CompositionRefused


class Receipt(BaseModel):
    paid: int


class Due(BaseModel):
    payments: list[dict[str, Any]]


def pay(payments: Iterable[dict[str, Any]]) -> Effect[Receipt]:
    """Pay a batch built where the call is made."""
    receipt = yield from call_tool("pay", {"batch": list(payments)}, Receipt)
    return receipt


def pay_mapped(rows: list[dict[str, Any]]) -> Effect[Receipt]:
    """The same call, holding the `map` it was given."""
    receipt = yield from call_tool("pay", {"batch": [{"rows": map(dict, rows)}]}, Receipt)
    return receipt


def pay_due() -> Effect[Receipt]:
    """Pay the batch an earlier step read, so a resumed run pays the batch that was approved."""
    due = yield from call_tool("payments_due", {"by": "2026-12-31"}, Due)
    receipt = yield from call_tool("pay", {"batch": due.payments}, Receipt)
    return receipt


PAYMENTS = [{"to": "acme", "cents": 1200}]


def main() -> None:
    print("pay:", RecordingHandler({"tool:pay": Receipt(paid=1)}).run(lambda: pay(iter(PAYMENTS))))
    answers = {"tool:payments_due": Due(payments=PAYMENTS), "tool:pay": Receipt(paid=1)}
    print("pay_due:", RecordingHandler(answers).run(pay_due))
    try:
        RecordingHandler({"tool:pay": Receipt(paid=1)}).run(lambda: pay_mapped(PAYMENTS))
    except CompositionRefused as refused:
        print("== refused ==")
        print(textwrap.fill(f"CompositionRefused: {refused}", 99))


if __name__ == "__main__":
    main()
