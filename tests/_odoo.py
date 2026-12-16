"""The live Odoo arm of the ERP port's tests: the pod `just odoo-up` starts, or a skip.

A test that reaches the live Odoo carries the `odoo` marker, which `just test` leaves out and
`just odoo-test` selects. The live arm shows that the scripted Odoo answers as Odoo does, and it is
the one arm that runs `FENCE`'s text, so it runs when the adapter, the scripted Odoo or Odoo's
version changes. A test that reaches it unmarked fails. `EFFECTIVE_REQUIRE_ODOO=1` turns the skip
into a failure, so a lane that asks for Odoo cannot pass on a run that never reached it.
"""

import os
import socket
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from decimal import Decimal
from functools import cache
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import pytest
from _tier import RUNNING

from effective.config.secrets import Secret, SecretRef
from examples.agentfirm.ar import Round
from examples.agentfirm.cases import SLA_CAP, Case
from examples.agentfirm.erp.odoo import ODOO_PASSWORD, OdooErp, Transport, XmlRpc
from examples.agentfirm.erp.port import Erp, Unknown
from examples.agentfirm.erp.scripted import READS, Partner, ScriptedOdoo

ERPS = ["scripted", pytest.param("odoo", marks=pytest.mark.odoo)]
"""The arms a test of the port runs on."""


@cache
def _connected() -> XmlRpc | str:
    url = urlsplit(os.environ.get("EFFECTIVE_ODOO_URL", "http://127.0.0.1:18069"))
    try:
        socket.create_connection((url.hostname, url.port or 80), timeout=1).close()
        return connected()
    except OSError as error:
        return f"no Odoo at {url.netloc}: {error}"


def environ_credentials(ref: SecretRef) -> Secret:
    """The development provider: the Odoo password from `EFFECTIVE_ODOO_PASSWORD`, defaulting to
    the one `just odoo-up` sets. It holds no other credential."""
    if ref != ODOO_PASSWORD:
        raise LookupError(ref.name)
    return Secret(ref, os.environ.get("EFFECTIVE_ODOO_PASSWORD", "admin"))


def connected() -> XmlRpc:
    """The server whose origin `EFFECTIVE_ODOO_URL` names, defaulting to the pod `just odoo-up`
    starts. Odoo serves its API at the origin's root, so a path on the URL is dropped."""
    env = os.environ.get
    return XmlRpc(
        env("EFFECTIVE_ODOO_URL", "http://127.0.0.1:18069"),
        env("EFFECTIVE_ODOO_DB", "spike"),
        env("EFFECTIVE_ODOO_USER", "admin"),
        environ_credentials,
    )


def odoo() -> XmlRpc:
    if not RUNNING.odoo:
        pytest.fail("a test that reaches the live Odoo carries the `odoo` marker")
    match _connected():
        case XmlRpc() as transport:
            return transport
        case reason:
            if os.environ.get("EFFECTIVE_REQUIRE_ODOO") in ("1", "true", "yes"):
                pytest.fail(f"EFFECTIVE_REQUIRE_ODOO is set and there is {reason}")
            pytest.skip(f"{reason}; `just odoo-up` starts one")


type Opened = tuple[Transport, dict[str, int], str]
"""An Odoo, the move of each invoice and payment it holds by the document's id, and the books'
name: a live Odoo keeps every run's books in one database."""


def opened(arm: str, cases: Sequence[Case]) -> Callable[[], Opened]:
    """Fresh books for `cases` on each call, on the scripted or the live Odoo."""
    match arm:
        case "scripted":

            def scripted() -> Opened:
                odoo = ScriptedOdoo.seeded(cases)
                return odoo, odoo.documents, ""

            return scripted
        case "odoo":
            transport = odoo()

            def live() -> Opened:
                tag = uuid4().hex[:8]
                return transport, seed(transport, cases, tag), tag

            return live
        case _:
            raise ValueError(f"no ERP arm {arm!r}")


def seed(transport: Transport, cases: Iterable[Case], tag: str) -> dict[str, int]:
    """Open each case's books: its customer, with `tag` as its reference, its posted invoice, and
    its payment, posted; returns the move of each invoice and payment by the
    document's id."""
    (bank,) = transport.call("account.journal", "search", [("type", "=", "bank")], limit=1)
    (outstanding,) = transport.call(
        "account.account", "search", [("name", "=", "Outstanding Receipts")]
    )
    documents = {}
    for case in cases:
        invoice, payment = case.invoice, case.payment
        customer = {"name": invoice.customer, "ref": tag}
        partner = transport.call("res.partner", "create", customer)
        line = {"name": "Platform fee", "quantity": 1, "price_unit": float(invoice.amount)}
        move = transport.call(
            "account.move",
            "create",
            {
                "move_type": "out_invoice",
                "partner_id": partner,
                "invoice_date": invoice.issued,
                "ref": invoice.id,
                "invoice_line_ids": [(0, 0, line | {"tax_ids": []})],
            },
        )
        transport.call("account.move", "action_post", [move])
        record = transport.call(
            "account.payment",
            "create",
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "partner_id": partner,
                "amount": float(payment.amount),
                "date": payment.received,
                "journal_id": bank,
                "memo": payment.id,
                "outstanding_account_id": outstanding,
            },
        )
        with suppress(Unknown):
            transport.call("account.payment", "action_post", [record])
        (paid,) = transport.call("account.payment", "read", [record], ["move_id"])
        documents[invoice.id], documents[payment.id] = move, paid["move_id"][0]
    return documents


def unseeded(arm: str) -> Transport:
    """An Odoo with no case's books opened, on the scripted or the live arm."""
    match arm:
        case "scripted":
            return ScriptedOdoo()
        case "odoo":
            return odoo()
        case _:
            raise ValueError(f"no ERP arm {arm!r}")


def faulted(arm: str, methods: Sequence[str]) -> list[int]:
    """The calls, counted from 1, that a sweep over a transport's `methods` faults on an arm.

    | arm        | the calls                                                         |
    |------------|-------------------------------------------------------------------|
    | `scripted` | every call                                                        |
    | `odoo`     | each call that writes, where a lost answer leaves a commit behind |

    A fault at a read loses no write, so on either arm it ends as a fault after the write before
    it. A replay overlapping a read sends the first attempt down a path that a kept position or
    the scripted arm's every-call sweep also reaches. The live arm keeps the calls where Odoo's
    own answer to a write decides what the retry finds."""
    match arm:
        case "scripted":
            return list(range(1, len(methods) + 1))
        case "odoo":
            return [at for at, method in enumerate(methods, 1) if method not in READS]
        case _:
            raise ValueError(arm)


def crashed[T](arm: str, points: Iterable[T]) -> Iterable[T]:
    """The engine crash points a durable sweep runs on an arm.

    | arm        | the crash points                           |
    |------------|--------------------------------------------|
    | `scripted` | every one                                  |
    | `odoo`     | none: the flow runs once on the live books |

    A crash's replay performs the crashed op again against the books. On the live books that
    retry is swept per write at the transport, faulted after each commit and replayed to find
    its own entry."""
    match arm:
        case "scripted":
            return points
        case "odoo":
            return ()
        case _:
            raise ValueError(arm)


def durable_sweeps[P](positions: Sequence[P]) -> list[Any]:
    """The `(position, arm)` cases of a durable crash sweep: each position on the scripted arm,
    and the live arm once, `unbroken`, since `crashed` gives it no crash point to place."""
    scripted = [pytest.param(p, "scripted", id=f"{p}-scripted") for p in positions]
    live = pytest.param(positions[0], "odoo", id="unbroken-odoo", marks=pytest.mark.odoo)
    return [*scripted, live]


def books(arm: str, cases: Sequence[Case]) -> Callable[[], Erp]:
    """A fresh ERP holding `cases`' books on each call, on the scripted or the live Odoo."""
    open_ = opened(arm, cases)
    return lambda: OdooErp(*open_())


TERMS = "30% Now, Balance 60 Days"
"""A payment term Odoo ships, which splits an invoice's receivable into two installment lines."""


def another_invoice(arm: str, amount: Decimal, installments: bool = False) -> tuple[OdooErp, str]:
    """`SLA_CAP`'s books holding a second invoice of `amount` for its customer, due at once or,
    with `installments`, under `TERMS`, and the new invoice's move."""
    transport, documents, books = opened(arm, [SLA_CAP])()
    match transport:
        case ScriptedOdoo() as odoo:
            customer = odoo.moves[documents[SLA_CAP.invoice.id]].partner
            shares = (Decimal("0.3"), Decimal("0.7")) if installments else (Decimal(1),)
            move = odoo.posted("out_invoice", customer, "2026-09-01", "INV-1004", amount, shares)
        case _:
            (held,) = transport.call(
                "account.move", "read", [documents[SLA_CAP.invoice.id]], ["partner_id"]
            )
            line = {"name": "Onboarding", "quantity": 1, "price_unit": float(amount)}
            invoice = {
                "move_type": "out_invoice",
                "partner_id": held["partner_id"][0],
                "invoice_date": "2026-09-01",
                "invoice_line_ids": [(0, 0, line | {"tax_ids": []})],
            }
            if installments:
                (terms,) = transport.call("account.payment.term", "search", [("name", "=", TERMS)])
                invoice["invoice_payment_term_id"] = terms
            move = transport.call("account.move", "create", invoice)
            transport.call("account.move", "action_post", [move])
    return OdooErp(transport, documents, books), str(move)


def another_customer(transport: Transport, name: str) -> int:
    """A second customer named `name`, with an invoice posted on its account; returns the
    invoice's move."""
    match transport:
        case ScriptedOdoo() as odoo:
            partner = next(odoo.ids)
            odoo.partners[partner] = Partner(name, "")
            return odoo.posted("out_invoice", partner, "2026-09-01", "INV-OTHER", Decimal(10))
        case _:
            partner = transport.call(
                "res.partner", "create", {"name": name, "ref": uuid4().hex[:8]}
            )
            line = {"name": "Platform fee", "quantity": 1, "price_unit": 10.0, "tax_ids": []}
            move = transport.call(
                "account.move",
                "create",
                {
                    "move_type": "out_invoice",
                    "partner_id": partner,
                    "invoice_date": "2026-09-01",
                    "invoice_line_ids": [(0, 0, line)],
                },
            )
            transport.call("account.move", "action_post", [move])
            return move


def fresh_round() -> Round:
    """The first round of books no other run keeps, since the test databases keep every run's
    ledger and the live Odoo every run's keys, under one case's ids."""
    return Round(f"books-{uuid4().hex[:12]}")
