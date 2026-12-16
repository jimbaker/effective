"""The ERP port on Odoo Community, over its external API.

| op                    | Odoo's write                                | how a replay finds it     |
|-----------------------|---------------------------------------------|---------------------------|
| `PostMemo`, `Reverse` | `load` a draft; claim the key; post         | the key; the move's state |
| `Apply`, `Unapply`    | `FENCE`: claim the key; match or unlink     | the claim                 |
| `Retire`              | claim the key void, or post the move it names | the claim               |

A key is claimed by creating its `ir.model.data` row, whose module and name are unique, so of two
attempts that overlap exactly one claims it: the other deletes its own draft, which never posted,
and posts the winner's. A draft carries its key's name in `narration`, so a replay after a crash
between the draft and the claim adopts that draft. A retire creates the same row naming no move,
`RETIRED`, so of a retire and a post, whichever creates the row first holds the key: a post that
finds the key void deletes its drafts and is refused, and a retire that finds a move posts it, if
it is still a draft, and answers it. Nothing loads into a move that exists, since a
second `load` appends its line to a draft. After a write raises, the adapter reads the state: Odoo
commits before it answers, and a method that returns nothing raises after it commits.

An apply and an unapply run as one server action, `FENCE`, so a claim and the match it records
commit together. A claim lives on the invoice, and a hold on each match its apply made or found, so
the matches a claim holds can be counted, and a hold goes with its match whoever removes it. Two
attempts that overlap on one key both try to claim it; the second's create violates the unique name
and rolls its whole action back, which reaches the adapter as `Unknown`, and the step's retry finds
the first's claim.
"""

import hashlib
import re
import xmlrpc.client
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from enum import StrEnum
from functools import partial
from typing import Any, Literal, Protocol, assert_never
from urllib.parse import urljoin

from effective.config.secrets import Credentialed, Credentials, SecretRef
from effective.markdown import plain

from ..cases import Case, Untermed
from .port import (
    NOTHING_TO_MATCH,
    Applied,
    Apply,
    Diverged,
    Entry,
    ErpOp,
    ErpResult,
    Found,
    Issue,
    Kind,
    Posted,
    PostMemo,
    Read,
    Receive,
    Refused,
    Retire,
    Retired,
    Reverse,
    Statement,
    Unapplied,
    Unapply,
    Unknown,
)

MODULE = "effective_keys"
RETIRED = "effective.retired"
"""The model a retired key's claim names, with no record: no move lands under the key."""
CUSTOMERS = "effective_customers"
"""The `ir.model.data` module a customer the port opened is named under, so it is opened once."""
DOCUMENTS = "effective_documents"
"""The `ir.model.data` module an issued invoice's document id is claimed under, apart from the
idempotency keys, so that `keyed` counts keys only."""
"""The `ir.model.data` module the keys live under. An update of a module collects that module's
rows, and this name is the port's alone, so its rows outlive every addon update."""


class Claim(StrEnum):
    """What a row `FENCE` writes records, as the `ir.model.data` module it lives under. A claim's
    name is its key's, so an apply and the undo naming it find each other, and a count of keyed
    entries never sees a claim. A hold's name is its key's and its match's.

    | module     | records                                                                   |
    |------------|---------------------------------------------------------------------------|
    | `APPLIED`  | the key's apply landed                                                    |
    | `REFUSED`  | the key's apply was refused                                               |
    | `UNDONE`   | the key's undo released its holds, and removed a match no other key held  |
    | `RELEASED` | the key's undo released its holds, and every match it held stands         |
    | `HELD`     | a match the key's apply made or found, until the key's undo or the match goes |
    """

    APPLIED = "effective_applied"
    REFUSED = "effective_refused"
    UNDONE = "effective_undone"
    RELEASED = "effective_released"
    HELD = "effective_held"


FENCE_NAME = "effective: apply or unapply once per claim"

FENCE = """
ask = env.context
data = env["ir.model.data"]
claims = ["effective_applied", "effective_refused", "effective_undone", "effective_released"]
held = data.search([("module", "in", claims), ("name", "=", ask["name"])]).mapped("module")
ended = [claim for claim in held if claim in ["effective_undone", "effective_released"]]
invoice = env["account.move"].browse(ask["invoice"])
env.cr.execute("UPDATE account_move SET write_date = write_date WHERE id = %s", [invoice.id])
line = env["account.move.line"].browse(ask["line"])
owed = invoice.line_ids.filtered(lambda row: row.account_id.account_type == "asset_receivable")
joined = lambda: (line.matched_debit_ids | line.matched_credit_ids).filtered(
    lambda join: join.debit_move_id in owed or join.credit_move_id in owed
)
hold = lambda join: "%s.%s" % (ask["name"], join.id)
holds = lambda found: data.search([("module", "=", "effective_held")] + found)
joins = joined()
mine = "effective_applied"
if ended:
    action = {"found": ended[0]}
elif held and ask["op"] == "apply":
    action = {"found": held[0]}
elif ask["op"] == "unapply":
    released = holds([("name", "in", [hold(join) for join in joins])])
    joins = joins.filtered(lambda join: join.id in released.mapped("res_id"))
    released.unlink()
    kept = holds([("model", "=", "account.partial.reconcile"), ("res_id", "in", joins.ids)])
    removed = joins.filtered(lambda join: join.id not in kept.mapped("res_id"))
    mine = "effective_undone" if removed else "effective_released"
    removed.unlink()
    action = {"found": "created"}
elif joins:
    action = {"found": "effective_applied"}
elif invoice.amount_residual and line.amount_residual:
    invoice.js_assign_outstanding_line(line.id)
    joins = joined()
    action = {"found": "created"}
else:
    mine = "effective_refused"
    action = {"found": mine}
if action["found"] not in held:
    claim = {"module": mine, "name": ask["name"], "model": "account.move"}
    data.create(dict(claim, res_id=invoice.id))
    if mine == "effective_applied":
        holding = {"module": "effective_held", "model": "account.partial.reconcile"}
        data.create([dict(holding, name=hold(join), res_id=join.id) for join in joins])
action["claim"] = action["found"] if action["found"] in held else mine
"""
"""The server action an apply and an unapply run, in one transaction that reads the claims, the
holds and the entry line's matches against the invoice as it acts. An apply answers the claim its
key holds; holding none, it claims the key as applied and holds each match it made or found
standing, or claims it as refused when the entry has nothing left or the invoice owes nothing. An
unapply answers its claim; holding none, it releases its key's holds and removes each match no
other key holds, claiming the key as undone when it removed one and released otherwise. Each
answer names the claim the key holds after it. Odoo deletes a match's holds with the match. Every
run writes its invoice's row first, so two runs on one invoice serialize: Odoo answers the later
one's write with a serialization failure and runs that call again, on a snapshot holding the
earlier one's claims and holds. The
adapter runs only an action holding exactly this code, and creates one on first use; whoever
administers Odoo's server actions can still change what runs between the lookup and the run, and
the port trusts them."""

CENT = Decimal("0.01")

FIELDS = [
    "move_type",
    "partner_id/.id",
    "invoice_date",
    "invoice_date_due",
    "ref",
    "narration",
    "invoice_origin",
    "reversed_entry_id/.id",
    "invoice_line_ids/name",
    "invoice_line_ids/quantity",
    "invoice_line_ids/price_unit",
    "invoice_line_ids/tax_ids/.id",
]
"""The columns of the row a draft is loaded from."""

TRANSIENT = ("could not serialize", "deadlock detected")
"""What Odoo says, among a load's messages, when the database aborted it for a concurrent
write: the load did not run, and may run again."""

ENTRY = (
    "id",
    "move_type",
    "amount_total",
    "date",
    "ref",
    "reversed_entry_id",
    "origin_payment_id",
    "invoice_origin",
)
"""The fields of a move that `OdooErp._entry` reads an entry from."""

DESCRIBED = (
    "move_type",
    "partner_id",
    "amount_total",
    "reversed_entry_id",
    "ref",
    "invoice_date_due",
    "invoice_origin",
)
"""The fields a keyed move is checked against the op by: a key names one move, and only it."""

ANOTHER_MOVE = "the key names another move"
"""What an op is refused with when its key names an entry it does not describe."""

MIRROR = {"out_refund": "out_invoice", "out_invoice": "out_refund"}
"""The move type of the entry that reverses a move of each type."""


class Transport(Protocol):
    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        """`method` of `model` on the server, raising `Unknown` when no answer could be read."""
        ...


ODOO_PASSWORD = SecretRef(scope="firm", name="odoo", purpose="erp")
"""The Odoo user's password, as the firm's config names it."""


class XmlRpc(Credentialed):
    """Odoo's XML-RPC API, from the standard library. The password is resolved through
    `credentials` at each call that sends it, never held, and a refusal names the operation and
    the fault's code or the error's type, since the server's text may echo what it was sent."""

    def __init__(
        self,
        url: str,
        db: str,
        user: str,
        credentials: Credentials,
        password: SecretRef = ODOO_PASSWORD,
    ) -> None:
        self.db, self.user, self.credentials, self.password = db, user, credentials, password
        self.common = xmlrpc.client.ServerProxy(urljoin(url, "/xmlrpc/2/common"))
        self.models = xmlrpc.client.ServerProxy(urljoin(url, "/xmlrpc/2/object"), allow_none=True)
        self._uid: Any = None

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        try:
            password = self.credentials(self.password).reveal()
            if self._uid is None:
                uid = self.common.authenticate(self.db, self.user, password, {})
                if type(uid) is not int or isinstance(uid, bool):
                    raise _NotAuthenticated
                self._uid = uid
            return self.models.execute_kw(
                self.db, self._uid, password, model, method, list(args), kwargs
            )
        except _NotAuthenticated:
            reason = "not authenticated"
        except xmlrpc.client.Fault as fault:
            reason = fault.faultCode if type(fault.faultCode) is int else "malformed fault"
        except Exception as error:
            reason = type(error).__name__
        # Raised outside the handler, so the refusal chains no exception the server's text rode in.
        raise Unknown(f"{model}.{method}: {reason}")


class ClaimDiverged(Diverged):
    """A claim, on a key or a document, names a record of a kind the port did not claim it for."""

    def __init__(self, claimed: str, held: object) -> None:
        super().__init__(claimed, held)
        self.claimed, self.held = claimed, held

    def __str__(self) -> str:
        return f"the claim on {self.claimed} names {self.held!r}"


class KeyRetired(Exception):
    """A key a retire holds void: an op under it lands nothing."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"key {self.name} was retired"


class CaseRefused(Exception):
    """A case whose books the ERP refused to open."""

    def __init__(self, case: str, refused: Refused) -> None:
        super().__init__(case, refused)
        self.case, self.reason = case, refused.reason

    def __str__(self) -> str:
        return f"the case {self.case} was not opened: {self.reason}"


class RetireUnread(Unknown):
    """A retire whose claim on the key, or the move its claim names, did not read as landed."""

    def __init__(self, name: str, held: object) -> None:
        super().__init__(name, held)
        self.name, self.held = name, held

    def __str__(self) -> str:
        return f"the retire of key {self.name} reads as {self.held!r}"


class PaymentUnread(Unknown):
    """A payment read back in a shape the port cannot answer from."""

    def __init__(self, payment: int, held: object, what: str) -> None:
        super().__init__(payment, held, what)
        self.payment, self.held, self.what = payment, held, what

    def __str__(self) -> str:
        return f"payment {self.payment} {self.what} {self.held!r}"


class CustomerUnread(Unknown):
    """A customer Odoo did not answer as loaded. Odoo's answer is left out, since a server may
    repeat what the call carried."""

    def __init__(self, customer: str) -> None:
        super().__init__(customer)
        self.customer = customer

    def __str__(self) -> str:
        return f"the customer {self.customer} did not load"


class ClaimUnread(Unknown):
    """An issue's document claim could not be read back after this attempt sent it: whether the
    claim landed is unknown, and a replay finds it."""

    def __init__(self, document: str) -> None:
        super().__init__(document)
        self.document = document

    def __str__(self) -> str:
        return f"the claim on document {self.document} could not be read"


class _NotAuthenticated(Exception):
    """The server did not accept the user and password; the call is refused, and the next one
    tries again."""


@dataclass(frozen=True)
class Row:
    """A move to load: an invoice, a memo, or with `reverses` set, the reversal of that move.

    `reason` is the line's description. An invoice also names `document`, the reference it is
    held by, and `due`, the day it falls due; a memo and a reversal are referenced by their
    reason and fall due as Odoo computes."""

    kind: str
    partner: int
    date: str
    reason: str
    amount: Decimal
    reverses: int | None = None
    document: str | None = None
    due: str | None = None
    origin: str | None = None
    """The invoice a memo is posted for, which Odoo keeps as the memo's source document."""

    def described(self, held: Mapping[str, Any]) -> Row:
        """The row that describes the move `held` reads as, with this row's date and reason; an
        invoice's reference and due day are read too, and the invoice a memo is for, so a key
        naming another invoice differs. A memo posted before memos named their invoice has none,
        and is taken as this row's."""
        reverses = _ids([held["reversed_entry_id"]])
        described = replace(
            self,
            kind=held["move_type"],
            partner=held["partner_id"][0],
            amount=cents(held["amount_total"]),
            reverses=reverses[0] if reverses else None,
            origin=held["invoice_origin"] or self.origin,
        )
        if self.document is None:
            return described
        return replace(
            described, document=held["ref"] or None, due=held["invoice_date_due"] or None
        )

    def values(self, name: str) -> list[str]:
        """The row's values in the order of `FIELDS`, carrying the key's name."""
        row = {
            "move_type": self.kind,
            "partner_id/.id": str(self.partner),
            "invoice_date": self.date,
            "invoice_date_due": self.due or "",
            "ref": self.reason if self.document is None else self.document,
            "narration": name,
            "invoice_origin": self.origin or "",
            "reversed_entry_id/.id": "" if self.reverses is None else str(self.reverses),
            "invoice_line_ids/name": self.reason,
            "invoice_line_ids/quantity": "1",
            "invoice_line_ids/price_unit": str(self.amount),
            "invoice_line_ids/tax_ids/.id": "",
        }
        return [row[column] for column in FIELDS]


KEY_NAME = re.compile(r"k_[0-9a-f]{32}")
"""A key's `ir.model.data` name, as a draft's narration carries it."""


def name_of(key: str, books: str = "") -> str:
    """The `ir.model.data` name an idempotency key is held under, in `books`: a key names an entry
    of its own books, so two sets in one database each keep their own."""
    held = document_name(books, key) if books else key
    return f"k_{hashlib.sha256(held.encode()).hexdigest()[:32]}"


def document_name(books: str, document: str) -> str:
    """The `ir.model.data` name an issued invoice's document id is claimed under, in `books`."""
    digest = hashlib.sha256(books.encode())
    digest.update(b"\0")
    digest.update(document.encode())
    return digest.hexdigest()[:32]


def cents(amount: Any) -> Decimal:
    return abs(Decimal(str(amount))).quantize(CENT)


@dataclass
class OdooErp:
    transport: Transport
    documents: Mapping[str, int]
    """The move of each invoice and payment the world holds, by the document's id."""
    books: str = ""
    """The books' name, which a key and a document's id are claimed under. A deployment keeps
    one set of books in its database, under the empty name; runs that share one database keep
    theirs apart by naming them."""

    def perform(self, op: ErpOp, key: str) -> ErpResult:
        match op:
            case Issue() | PostMemo() | Reverse():
                return self._unretired(key, partial(self._keyed, key, op))
            case Receive():
                return self._unretired(key, partial(self._receipt, key, op))
            case Apply() | Unapply():
                return self._matching(op, key)
            case Retire(retires=retires, expects=expects):
                return self._retire(retires, expects)
            case Read(invoice=invoice) if self._held(invoice):
                return Statement(owed=self.residual(invoice), entries=self.entries(invoice))
            case Read(invoice=invoice):
                return Refused(reason="no document the books hold", about={"invoice": invoice})
            case unreachable:
                assert_never(unreachable)

    def open(self, case: Case) -> None:
        """Hold `case` in these books, which are named: its customer, its invoice, and its payment,
        both posted. A case opened again is held once."""
        if case.terms is None:
            raise Untermed(case.name)
        invoice, payment = case.invoice, case.payment
        if invoice.customer not in self._customers():
            self._open_customer(invoice.customer)
        issue = Issue(
            document=invoice.id,
            customer=invoice.customer,
            amount=invoice.amount,
            date=invoice.issued,
            due=case.terms.due.isoformat(),
            reason=plain(t"services for {invoice.period}"),
        )
        receive = Receive(
            document=payment.id,
            customer=payment.customer,
            amount=payment.amount,
            date=payment.received,
        )
        for op in (issue, receive):
            opened = self.perform(op, plain(t"open {op.document}"))
            if isinstance(opened, Refused):
                raise CaseRefused(case.name, opened)

    def _open_customer(self, name: str) -> None:
        """A customer of these books, loaded under a name of its own in the database, or found
        there once another opening has loaded it."""
        held = plain(t"{CUSTOMERS}.{document_name(self.books, name)}")
        row = [held, name, self.books]
        match self.transport.call("res.partner", "load", ["id", "name", "ref"], [row]):
            case {"ids": [int()]}:
                return
            case _ if name in self._customers():
                return
            case _:
                raise CustomerUnread(name)

    def _unretired(self, key: str, landed: Callable[[], ErpResult]) -> ErpResult:
        """What `landed` answers, or a refusal when the key is retired: no draft under the key's
        name will post, so each is deleted."""
        try:
            return landed()
        except KeyRetired as retired:
            self._reap(retired.name, 0)
            self._reap_payments_named(retired.name)
            return Refused(reason="the key was retired", about={"key": retired.name})

    def _retire(self, key: str, expects: PostMemo | None) -> Retired | Refused:
        """The entry the key names, a move or a received payment's, posted if it is still a
        draft, or the key held void. An entry that is not the memo expected is refused, before it
        is posted."""
        name, found = name_of(key, self.books), Found.EXISTING
        if self._claim(name, MODULE) is None:
            void = {"module": MODULE, "name": name, "model": RETIRED, "res_id": 0}
            try:
                self.transport.call("ir.model.data", "create", void)
                found = Found.CREATED
            except Unknown:
                pass
        match self._claim(name, MODULE):
            case (model, _) if model == RETIRED:
                return Retired(entry=None, standing=False, found=found)
            case ("account.move", int(move)) if expects is not None:
                return self._retired_memo(name, move, expects)
            case ("account.move", int(move)):
                return self._retired_entry(self._posted_move(name, move))
            case ("account.payment", int(payment)) if expects is not None:
                return Refused(reason=ANOTHER_MOVE, about={"payment": str(payment)})
            case ("account.payment", int(payment)):
                return self._retired_entry(self._posted_payment(name, payment))
            case None:
                raise RetireUnread(name, None)
            case unexpected:
                raise ClaimDiverged(name, unexpected)

    def _retired_memo(self, name: str, move: int, expects: PostMemo) -> Retired | Refused:
        """The move a retired key names, when it is the memo expected, read again once posted."""
        asked: Row | Refused = self._row(expects, fresh=False)
        match asked:
            case Refused():
                return asked
            case Row():
                another = Refused(reason=ANOTHER_MOVE, about={"move": str(move)})
                if asked.described(self._read(move, *DESCRIBED)) != asked:
                    return another
                self._posted_move(name, move)
                if asked.described(self._read(move, *DESCRIBED)) != asked:
                    return another
                return self._retired_entry(move)
            case unreachable:
                assert_never(unreachable)

    def _retired_entry(self, move: int) -> Retired:
        return Retired(entry=str(move), standing=not self._reversed(move), found=Found.EXISTING)

    def _posted_move(self, name: str, move: int) -> int:
        """The move a retired key names, posted if it is still a draft."""
        if self._read(move, "state")["state"] == "draft":
            with suppress(Unknown):
                self.transport.call("account.move", "action_post", [move])
        if (state := self._read(move, "state")["state"]) != "posted":
            raise RetireUnread(name, {"move": move, "state": state})
        return move

    def _posted_payment(self, name: str, payment: int) -> int:
        """The entry of the payment a retired key names, posted if it is still a draft."""
        if self._payment(payment, "state")["state"] == "draft":
            with suppress(Unknown):
                self.transport.call("account.payment", "action_post", [payment])
        match self._payment(payment, "state", "move_id"):
            case {"state": "paid" | "reconciled", "move_id": [int(move), *_]}:
                return move
            case unexpected:
                raise RetireUnread(name, unexpected)

    def _matching(self, op: Apply | Unapply, key: str) -> ErpResult:
        match self._pair(op.entry, op.invoice):
            case Refused() as refused:
                return refused
            case moved, owing:
                match op:
                    case Apply():
                        return self._apply(moved, owing, key)
                    case Unapply(undoes=undoes):
                        return self._unapply(moved, owing, undoes)
                    case unreachable:
                        assert_never(unreachable)
            case unreachable:
                assert_never(unreachable)

    def entries(self, invoice: str) -> list[Entry]:
        domain = [("partner_id", "=", self._partner(invoice)), ("state", "=", "posted")]
        rows = self.transport.call("account.move", "search_read", domain, [*ENTRY], order="id")
        return [self._entry(row) for row in rows]

    def residual(self, document: str) -> Decimal:
        return self._owed(self._receivables(self._known(document)))

    def keyed(self, invoice: str) -> int:
        domain = [("partner_id", "=", self._partner(invoice))]
        moves = self.transport.call("account.move", "search", domain)
        held = [("module", "=", MODULE), ("model", "=", "account.move"), ("res_id", "in", moves)]
        return self.transport.call("ir.model.data", "search_count", held)

    def _move(self, ref: str) -> int | None:
        """The move a document id or an entry id names: a document the world seeded, an entry's
        own id, or an invoice the port issued under that document id."""
        held: int | None = self.documents.get(ref)
        match held:
            case int(move):
                return move
            case None if ref.isdigit():
                return int(ref)
            case None:
                return self._issued(ref)
            case unreachable:
                assert_never(unreachable)

    def _held(self, document: str) -> bool:
        """Whether `document` names a document the books hold: one the world seeded, or an
        invoice the port issued; an entry's own id names no document."""
        return document in self.documents or self._issued(document) is not None

    def _issued(self, document: str) -> int | None:
        """The posted entry the port landed under `document` in these books, by its claim and
        checked against it: an invoice issued under that id, or the move of a payment received
        under it. A claim naming another record names no document."""
        match self._claim(document_name(self.books, document), DOCUMENTS):
            case None:
                return None
            case ("account.payment", int(payment)) if not self._exists("account.payment", payment):
                return None
            case ("account.move", int(move)) if not self._exists("account.move", move):
                return None
            case ("account.move", int(move)):
                held = self._read(move, "state", "move_type", "ref")
                issued = (held["state"], held["move_type"], held["ref"])
                return move if issued == ("posted", "out_invoice", document) else None
            case ("account.payment", int(payment)):
                match self._payment(payment, "state", "memo", "move_id"):
                    case {
                        "state": "paid" | "reconciled",
                        "memo": memo,
                        "move_id": [int(move), *_],
                    } if memo == document:
                        return move
                    case _:
                        return None
            case unexpected:
                raise ClaimDiverged(document, unexpected)

    def _exists(self, model: str, record: int) -> bool:
        """Whether the record a claim names is still there: Odoo deletes a record's own claims
        with it, but a claim made after the record was deleted names nothing."""
        return bool(self.transport.call(model, "search", [("id", "=", record)]))

    def _payment(self, payment: int, *fields: str) -> dict[str, Any]:
        match self.transport.call("account.payment", "read", [payment], list(fields)):
            case [dict() as row]:
                return row
            case unexpected:
                raise PaymentUnread(payment, unexpected, "reads as")

    def _customers(self) -> dict[str, list[int]]:
        """The partners the books hold a document for, and those opened in books of this name, by
        the partner's name; two customers may share one."""
        domain = [("id", "in", list(self.documents.values()))]
        rows = self.transport.call("account.move", "search_read", domain, ["partner_id"])
        held = [tuple(row["partner_id"]) for row in rows if row["partner_id"]]
        if self.books:
            domain = [("ref", "=", self.books)]
            rows = self.transport.call("res.partner", "search_read", domain, ["name"])
            held += [(row["id"], row["name"]) for row in rows]
        named: dict[str, list[int]] = {}
        for partner, name in dict.fromkeys(held):
            named.setdefault(name, []).append(partner)
        return named

    def _pair(self, entry: str, invoice: str) -> tuple[int, int] | Refused:
        """The entry and the invoice, when the entry is a posted credit on the account of the
        posted invoice's customer."""
        moved, owing = self._move(entry), self._move(invoice)
        fields = ["move_type", "state", "partner_id", "origin_payment_id"]
        domain = [("id", "in", [moved, owing])]
        found = self.transport.call("account.move", "search_read", domain, fields)
        rows = {row["id"]: row for row in found}
        match rows.get(moved), rows.get(owing):
            case (
                {"id": int(credited), "state": "posted", "partner_id": [int(customer), *_]},
                {"id": int(owed), "state": "posted", "move_type": "out_invoice"} as invoiced,
            ) if customer == invoiced["partner_id"][0] and _credit(rows[credited]):
                return credited, owed
            case _:
                return Refused(
                    reason="the entry is not a posted credit of the posted invoice's customer",
                    about={"entry": entry, "invoice": invoice},
                )

    def _known(self, ref: str) -> int:
        match self._move(ref):
            case int(move):
                return move
            case None:
                raise LookupError(f"no document or entry {ref!r}")
            case unreachable:
                assert_never(unreachable)

    def _read(self, move: int, *fields: str) -> dict[str, Any]:
        match self.transport.call("account.move", "read", [move], list(fields)):
            case [dict() as row]:
                return row
            case unexpected:
                raise Unknown(f"move {move} reads as {unexpected!r}")

    def _partner(self, invoice: str) -> int:
        return self._read(self._known(invoice), "partner_id")["partner_id"][0]

    def _entry(self, row: Mapping[str, Any]) -> Entry:
        match row:
            case {"reversed_entry_id": [int(original), *_]}:
                kind, reverses = Kind.REVERSAL, str(original)
            case {"move_type": "out_refund"}:
                kind, reverses = Kind.CREDIT_MEMO, None
            case {"move_type": "out_invoice"}:
                kind, reverses = Kind.INVOICE, None
            case {"move_type": "entry", "origin_payment_id": [int(), *_]}:
                kind, reverses = Kind.PAYMENT, None
            case _:
                kind, reverses = Kind.OTHER, None
        return Entry(
            id=str(row["id"]),
            kind=kind,
            amount=cents(row["amount_total"]),
            period=row["date"][:7],
            reason=row["ref"] or "",
            reverses=reverses,
            invoice=row["invoice_origin"] or None,
        )

    def _row(self, op: Issue | PostMemo | Reverse, fresh: bool) -> Row | Refused:
        """The move the op describes; a `fresh` op, not yet landed, is also checked to be one
        that can land."""
        match op:
            case Issue():
                return self._invoice(op, fresh)
            case PostMemo(amount=amount) if amount <= 0 or amount != amount.quantize(CENT):
                return Refused(
                    reason="a memo is a positive amount in cents", about={"amount": str(amount)}
                )
            case PostMemo(invoice=invoice) if (owing := self._move(invoice)) is not None:
                held = self._read(owing, "partner_id", *ENTRY)
                if self._entry(held).kind is not Kind.INVOICE:
                    return Refused(
                        reason="a memo is posted for an invoice", about={"ref": invoice}
                    )
                partner, document = held["partner_id"][0], held["ref"] or invoice
                return Row("out_refund", partner, op.date, op.reason, op.amount, origin=document)
            case Reverse(entry=entry) if (move := self._move(entry)) is not None:
                match self._reversal(move, op.reason):
                    case Row() if fresh and self._matches(move):
                        return Refused(
                            reason="a matched entry is unapplied before it is reversed",
                            about={"entry": entry},
                        )
                    case described:
                        return described
            case PostMemo(invoice=ref) | Reverse(entry=ref):
                return Refused(reason="no document or entry is held", about={"ref": ref})

    def _invoice(self, op: Issue, fresh: bool) -> Row | Refused:
        """The invoice an issue describes, to a customer the books hold."""
        if op.amount <= 0 or op.amount != op.amount.quantize(CENT):
            return Refused(
                reason="an invoice is a positive amount in cents", about={"amount": str(op.amount)}
            )
        if fresh and self._move(op.document) is not None:
            return Refused(
                reason="the books already hold the document", about={"document": op.document}
            )
        match self._customers():
            case {op.customer: [int(partner)]}:
                return Row(
                    "out_invoice",
                    partner,
                    op.date,
                    op.reason,
                    op.amount,
                    document=op.document,
                    due=op.due,
                )
            case {op.customer: [_, _, *_]}:
                return Refused(
                    reason="two customers the books hold share the name",
                    about={"customer": op.customer},
                )
            case _:
                return Refused(
                    reason="no customer the books hold",
                    about={"customer": op.customer},
                )

    def _reversal(self, move: int, reason: str) -> Row | Refused:
        fields = ("move_type", "partner_id", "invoice_date", "amount_total", "state")
        match self._read(move, *fields):
            case {"state": "posted", "move_type": str(kind)} as original if kind in MIRROR:
                partner, date = original["partner_id"][0], original["invoice_date"]
                amount = cents(original["amount_total"])
                return Row(MIRROR[kind], partner, date, reason, amount, reverses=move)
            case {"state": state, "move_type": kind}:
                return Refused(
                    reason="a posted invoice, memo or payment is reversed here",
                    about={"move": str(move), "state": str(state), "kind": str(kind)},
                )
            case unexpected:
                raise Unknown(f"move {move} reads as {unexpected!r}")

    def _claim(self, name: str, module: str) -> tuple[str, int] | None:
        """The model and record a claim names, or nothing when none is held."""
        match self._held_claim(name, module):
            case None:
                return None
            case (_, model, record):
                return model, record
            case unreachable:
                assert_never(unreachable)

    def _held_claim(self, name: str, module: str) -> tuple[int, str, int] | None:
        """The claim held under `name`: its own id, and the model and record it names."""
        domain = [("module", "=", module), ("name", "=", name)]
        match self.transport.call("ir.model.data", "search_read", domain, ["model", "res_id"]):
            case []:
                return None
            case [{"id": int(claim), "model": str(model), "res_id": int(record)}]:
                return claim, model, record
            case unexpected:
                raise Diverged(f"key {name} names {unexpected!r}")

    def _resolved(
        self, name: str, module: str = MODULE, model: str = "account.move"
    ) -> int | None:
        match self._claim(name, module):
            case None:
                return None
            case (held, _) if held == RETIRED:
                raise KeyRetired(name)
            case (held, int(record)) if held == model:
                return record
            case unexpected:
                raise ClaimDiverged(name, unexpected)

    def _keyed(self, key: str, op: Issue | PostMemo | Reverse) -> ErpResult:
        name = name_of(key, self.books)
        landed = self._resolved(name)
        match landed, self._row(op, fresh=landed is None):
            case None, Refused() if self._resolved(name) is not None:
                return self._keyed(key, op)
            case _, Refused() as refused:
                return refused
            case int(move), Row() as row:
                self._reap(name, move)
                return self._posted(move, row, Found.EXISTING)
            case None, Row() as row:
                match self._claimed(name, row):
                    case Refused() as refused:
                        return refused
                    case move, found:
                        return self._posted(move, row, found)
                    case unreachable:
                        assert_never(unreachable)

    def _draft(self, name: str, row: Row) -> tuple[int, Found] | Refused:
        """The draft this attempt claims under the key's name: one an earlier attempt loaded and
        did not claim, or a new one."""
        match self._orphan(name):
            case int(draft):
                return draft, Found.EXISTING
            case None:
                match self._drafted(name, row):
                    case Refused() as refused:
                        return refused
                    case int(draft):
                        return draft, Found.CREATED
                    case unreachable:
                        assert_never(unreachable)
            case unreachable:
                assert_never(unreachable)

    def _claimed(self, name: str, row: Row) -> tuple[int, Found] | Refused:
        """The move the key names once this attempt has claimed it, or lost it to another."""
        match self._draft(name, row):
            case Refused() as refused:
                return refused
            case (draft, _) if row.described(self._read(draft, *DESCRIBED)) != row:
                # Checked however the draft was found: an orphan adopted, or one recovered after
                # a load whose answer was lost, may be another attempt's under the same key.
                return Refused(reason=ANOTHER_MOVE, about={"move": str(draft)})
            case (draft, found):
                loaded = draft
            case unreachable:
                assert_never(unreachable)
        if row.document is not None:
            match self._document(name, row, draft):
                case Refused() as refused:
                    return refused
                case int(held):
                    draft = held
                case unreachable:
                    assert_never(unreachable)
        claim = {"module": MODULE, "name": name, "model": "account.move", "res_id": draft}
        with suppress(Unknown):
            self.transport.call("ir.model.data", "create", claim)
        match self._resolved(name):
            case int(move) if move == loaded:
                return move, found
            case int(move):
                self._reap(name, move)
                return move, Found.EXISTING
            case None:
                raise Unknown(f"key {name} was not claimed")

    def _document(self, name: str, row: Row, draft: int) -> int | Refused:
        """The draft that holds the invoice's document id once this attempt has claimed it: this
        attempt's, or an earlier attempt's under the same key. A claim whose move is gone, or is a
        draft whose key landed another move, is removed and claimed again; a document another key
        holds is refused, and this attempt's draft deleted, since it never posted."""
        document = row.document or ""
        claimed = document_name(self.books, document)
        claim = {"module": DOCUMENTS, "name": claimed, "model": "account.move", "res_id": draft}
        for _ in range(2):
            with suppress(Unknown):
                self.transport.call("ir.model.data", "create", claim)
            match self._held_claim(claimed, DOCUMENTS):
                case (_, "account.move", int(held)) if held == draft:
                    return draft
                case (int(stale), "account.move", int(held)) if self._stale_move(held):
                    self._release(stale)
                case (_, "account.move", int(held)) if name in (
                    self._read(held, "narration")["narration"] or ""
                ):
                    if row.described(self._read(held, *DESCRIBED)) != row:
                        return Refused(reason=ANOTHER_MOVE, about={"move": str(held)})
                    return held
                case None:
                    raise ClaimUnread(document)
                case _:
                    break
        with suppress(Unknown):
            self.transport.call("account.move", "unlink", [draft])
        return Refused(reason="the books already hold the document", about={"document": document})

    def _stale_move(self, move: int) -> bool:
        """Whether a document claim's move will never post: it is gone, or it is a draft whose
        key has landed another move."""
        if not self._exists("account.move", move):
            return True
        held = self._read(move, "state", "narration")
        found = KEY_NAME.search(held["narration"] or "")
        if held["state"] != "draft" or found is None:
            return False
        try:
            landed = self._resolved(found.group(0))
        except KeyRetired:
            return True
        return landed is not None and landed != move

    def _receipt(self, key: str, op: Receive) -> ErpResult:
        """A customer's payment, landed as an issue is: a draft payment carrying the key's name
        in its `payment_reference`, checked against the op, its document claimed, then its key,
        then posted."""
        name = name_of(key, self.books)
        if (landed := self._resolved(name, model="account.payment")) is not None:
            return self._received(landed, op, Found.EXISTING)
        match self._payee(op):
            case Refused() as refused:
                if self._resolved(name, model="account.payment") is not None:
                    return self._receipt(key, op)
                return refused
            case int(partner):
                return self._pay(name, op, partner)
            case unreachable:
                assert_never(unreachable)

    def _pay(self, name: str, op: Receive, partner: int) -> ErpResult:
        """Draft the payment, claim its document and then its key, and post what the key names.
        An attempt under the same key may land first and delete this attempt's draft, so a call
        that fails once the key has landed answers from what landed."""
        try:
            return self._drafted_and_claimed(name, op, partner)
        except Unknown:
            if (landed := self._resolved(name, model="account.payment")) is None:
                raise
            return self._received(landed, op, Found.EXISTING)

    def _drafted_and_claimed(self, name: str, op: Receive, partner: int) -> ErpResult:
        draft, found = self._payment_draft(name, op, partner)
        if not self._describes(draft, op):
            return Refused(reason="the key names another payment", about={"payment": str(draft)})
        match self._payment_document(name, op, draft):
            case Refused() as refused:
                return refused
            case int(held):
                draft = held
            case unreachable:
                assert_never(unreachable)
        claim = {"module": MODULE, "name": name, "model": "account.payment", "res_id": draft}
        with suppress(Unknown):
            self.transport.call("ir.model.data", "create", claim)
        match self._resolved(name, model="account.payment"):
            case int(payment) if payment == draft:
                return self._received(payment, op, found)
            case int(payment):
                return self._received(payment, op, Found.EXISTING)
            case None:
                raise ClaimUnread(op.document)

    def _payment_document(self, name: str, op: Receive, draft: int) -> int | Refused:
        """The draft payment that holds the document id once this attempt has claimed it: this
        attempt's, or an earlier attempt's under the same key for the same payment. A claim whose
        payment is gone, or is a draft whose key landed another payment, will never post, so it
        is removed and claimed again; a document another key holds is refused, and this attempt's
        draft deleted."""
        claimed = document_name(self.books, op.document)
        held = {"module": DOCUMENTS, "name": claimed, "model": "account.payment", "res_id": draft}
        for _ in range(2):
            with suppress(Unknown):
                self.transport.call("ir.model.data", "create", held)
            match self._held_claim(claimed, DOCUMENTS):
                case (_, "account.payment", int(holder)) if holder == draft:
                    return draft
                case (int(stale), "account.payment", int(holder)) if self._stale(holder):
                    self._release(stale)
                case (_, "account.payment", int(holder)) if self._payment(
                    holder, "payment_reference"
                )["payment_reference"] == name and self._describes(holder, op):
                    return holder
                case None:
                    raise ClaimUnread(op.document)
                case _:
                    break
        with suppress(Unknown):
            self.transport.call("account.payment", "unlink", [draft])
        return Refused(
            reason="the books already hold the document", about={"document": op.document}
        )

    def _stale(self, payment: int) -> bool:
        """Whether a document claim's payment will never post: it is gone, or it is a draft whose
        key has landed another payment."""
        if not self._exists("account.payment", payment):
            return True
        held = self._payment(payment, "state", "payment_reference")
        if held["state"] != "draft" or not held["payment_reference"]:
            return False
        try:
            landed = self._resolved(held["payment_reference"], model="account.payment")
        except KeyRetired:
            return True
        return landed is not None and landed != payment

    def _release(self, claim: int) -> None:
        """Remove the stale document claim judged, by its own id, so the document can be claimed
        again; a replacement another attempt made since is a claim of its own, and stands."""
        with suppress(Unknown):
            self.transport.call("ir.model.data", "unlink", [claim])

    def _payee(self, op: Receive) -> int | Refused:
        """The customer a fresh receipt is from, when it can land."""
        if not _is_day(op.date):
            return Refused(reason="a payment's date is a day", about={"date": op.date})
        if op.amount <= 0 or op.amount != op.amount.quantize(CENT):
            return Refused(
                reason="a payment is a positive amount in cents", about={"amount": str(op.amount)}
            )
        if self._move(op.document) is not None:
            return Refused(
                reason="the books already hold the document", about={"document": op.document}
            )
        match self._customers():
            case {op.customer: [int(partner)]}:
                return partner
            case {op.customer: [_, _, *_]}:
                return Refused(
                    reason="two customers the books hold share the name",
                    about={"customer": op.customer},
                )
            case _:
                return Refused(
                    reason="no customer the books hold",
                    about={"customer": op.customer},
                )

    def _payment_draft(self, name: str, op: Receive, partner: int) -> tuple[int, Found]:
        """A draft payment under the key's name: one an earlier attempt created and did not
        claim, or a new one."""
        domain = [("payment_reference", "=", name), ("state", "=", "draft")]
        match self.transport.call("account.payment", "search", domain, order="id"):
            case [int(draft), *_]:
                return draft, Found.EXISTING
            case _:
                pass
        (bank,) = self.transport.call(
            "account.journal", "search", [("type", "=", "bank")], limit=1
        )
        values = {
            "payment_type": "inbound",
            "partner_type": "customer",
            "partner_id": partner,
            "amount": float(op.amount),
            "date": op.date,
            "journal_id": bank,
            "memo": op.document,
            "payment_reference": name,
        }
        try:
            return self.transport.call("account.payment", "create", values), Found.CREATED
        except Unknown:
            match self.transport.call("account.payment", "search", domain, order="id"):
                case [int(draft), *_]:
                    return draft, Found.EXISTING
                case _:
                    raise

    def _describes(self, payment: int, op: Receive) -> bool:
        """Whether the payment is the one the op asks for: from the op's customer, of its amount,
        on its day, under its document id."""
        held = self._payment(payment, "partner_id", "amount", "date", "memo", "payment_type")
        partner = held["partner_id"][0] if held["partner_id"] else None
        return partner in self._customers().get(op.customer, []) and (
            cents(held["amount"]),
            held["date"],
            held["memo"],
            held["payment_type"],
        ) == (op.amount, op.date, op.document, "inbound")

    def _received(self, payment: int, op: Receive, found: Found) -> Posted | Refused:
        """The payment the key names, checked against the op and posted, as the entry it posted."""
        if not self._describes(payment, op):
            return Refused(reason="the key names another payment", about={"payment": str(payment)})
        held = self._payment(payment, "state")
        if held["state"] == "draft":
            with suppress(Unknown):
                self.transport.call("account.payment", "action_post", [payment])
        self._reap_payments(payment)
        match self._payment(payment, "state", "move_id"):
            case {"state": "paid" | "reconciled", "move_id": [int(move), *_]}:
                return Posted(entry=str(move), amount=op.amount, period=op.date[:7], found=found)
            case unexpected:
                raise PaymentUnread(payment, unexpected, "did not post:")

    def _reap_payments(self, kept: int) -> None:
        """Delete every draft payment under the kept one's key name but the kept one."""
        reference = self._payment(kept, "payment_reference")["payment_reference"]
        self._reap_payments_named(reference, kept)

    def _reap_payments_named(self, name: str, kept: int = 0) -> None:
        """Delete every draft payment under the key's name but the kept one."""
        domain = [("payment_reference", "=", name), ("state", "=", "draft"), ("id", "!=", kept)]
        for draft in self.transport.call("account.payment", "search", domain, order="id"):
            with suppress(Unknown):
                self.transport.call("account.payment", "unlink", [draft])

    def _reap(self, name: str, kept: int) -> None:
        """Delete every draft loaded under the key's name but the move the key names: a loser's
        draft, or one a crash left behind. None of them ever posted."""
        domain = [("narration", "ilike", name), ("state", "=", "draft"), ("id", "!=", kept)]
        for draft in self.transport.call("account.move", "search", domain, order="id"):
            with suppress(Unknown):
                self.transport.call("account.move", "unlink", [draft])

    def _matches(self, move: int) -> bool:
        """Whether any of the move's receivable lines is matched."""
        return any(self._partials(line)[0] for line in self._receivables(move))

    def _orphan(self, name: str) -> int | None:
        """A draft an earlier attempt loaded under the key's name and did not claim."""
        domain = [("narration", "ilike", name), ("state", "=", "draft")]
        match self.transport.call("account.move", "search", domain, order="id"):
            case [int(draft), *_]:
                return draft
            case _:
                return None

    def _drafted(self, name: str, row: Row) -> int | Refused:
        try:
            answer = self.transport.call("account.move", "load", FIELDS, [row.values(name)])
        except Unknown:
            match self._orphan(name):
                case int(draft):
                    return draft
                case None:
                    raise
                case unreachable:
                    assert_never(unreachable)
        match answer:
            case {"ids": [int(move)]}:
                return move
            case {"ids": False, "messages": [*messages]}:
                reasons = [str(m.get("message")) for m in messages]
                if any(transient in reason for reason in reasons for transient in TRANSIENT):
                    raise Unknown(f"the load was aborted: {reasons}")
                return Refused(reason="; ".join(reasons))
            case unexpected:
                raise Unknown(f"load answered {unexpected!r}")

    def _posted(self, move: int, row: Row, found: Found) -> Posted | Refused:
        fields = ("state", "date", *DESCRIBED)
        match self._read(move, *fields):
            case held if row.described(held) != row:
                return Refused(reason=ANOTHER_MOVE, about={"move": str(move)})
            case {"state": "draft"}:
                with suppress(Unknown):
                    self.transport.call("account.move", "action_post", [move])
            case {"state": "posted"}:
                pass
            case unexpected:
                raise Unknown(f"move {move} reads as {unexpected!r}")
        match self._read(move, *fields):
            case held if row.described(held) != row:
                return Refused(reason=ANOTHER_MOVE, about={"move": str(move)})
            case {"state": "posted"} if self._reversed(move):
                return Refused(reason="the key names a reversed move", about={"move": str(move)})
            case {"state": "posted", "date": str(date), "amount_total": total}:
                return Posted(entry=str(move), amount=cents(total), period=date[:7], found=found)
            case unexpected:
                raise Unknown(f"move {move} did not post: {unexpected!r}")

    def _reversed(self, move: int) -> bool:
        """Does a posted entry reverse `move`?"""
        domain = [("reversed_entry_id", "=", move), ("state", "=", "posted")]
        return bool(self.transport.call("account.move", "search", domain))

    def _receivables(self, move: int) -> list[int]:
        """The move's receivable lines: one for a memo or a payment, one per installment for an
        invoice."""
        domain = [("move_id", "=", move), ("account_id.account_type", "=", "asset_receivable")]
        return self.transport.call("account.move.line", "search", domain, order="id")

    def _partials(self, line: int) -> tuple[list[int], Decimal]:
        """Every match on `line`, and what `line` has left."""
        fields = ["amount_residual", "matched_debit_ids", "matched_credit_ids"]
        match self.transport.call("account.move.line", "read", [line], fields):
            case [{"amount_residual": residual, "matched_debit_ids": [*debits]} as row]:
                return [*debits, *row["matched_credit_ids"]], cents(residual)
            case unexpected:
                raise Unknown(f"line {line} reads as {unexpected!r}")

    def _matched(self, line: int, against: Collection[int]) -> tuple[list[int], Decimal]:
        """The matches joining `line` to any of the lines `against`, and what `line` has left."""
        partials, residual = self._partials(line)
        if not partials or not against:
            return [], cents(residual)
        sides = ["debit_move_id", "credit_move_id"]
        domain = [("id", "in", partials)]
        rows = self.transport.call("account.partial.reconcile", "search_read", domain, sides)
        joined = [p["id"] for p in rows if set(against) & set(_ids(p[side] for side in sides))]
        return joined, cents(residual)

    def _owed(self, lines: Iterable[int]) -> Decimal:
        return sum((self._matched(line, ())[1] for line in lines), Decimal(0))

    def _apply(self, entry: int, invoice: int, key: str) -> Applied | Refused:
        match self._receivables(entry), self._receivables(invoice):
            case [line], ([_, *_] as against):
                pass
            case lines, against:
                return _unmatchable(entry, lines, invoice, against)
        found, _ = self._fenced("apply", key, invoice=invoice, line=line)
        match found, self._matched(line, against):
            case Claim.UNDONE | Claim.RELEASED, _:
                return _undone(entry, invoice)
            case Claim.REFUSED, _:
                return Refused(reason=NOTHING_TO_MATCH, about=_moves(entry, invoice))
            case Claim.APPLIED, (_, residual):
                return Applied(residual=residual, found=Found.EXISTING)
            case None, ([_, *_], residual):
                return Applied(residual=residual, found=Found.CREATED)
            case _:
                raise Unknown(f"move {entry} was not matched against {invoice}: {found}")

    def _unapply(self, entry: int, invoice: int, undoes: str) -> Unapplied | Refused:
        match self._receivables(entry), self._receivables(invoice):
            case [line], ([_, *_] as against):
                pass
            case lines, against:
                return _unmatchable(entry, lines, invoice, against)
        found, claim = self._fenced("unapply", undoes, invoice=invoice, line=line)
        match found, claim, self._matched(line, against):
            case Claim.UNDONE | Claim.RELEASED, _, (_, residual):
                return Unapplied(
                    residual=residual, found=Found.EXISTING, removed=found is Claim.UNDONE
                )
            case None, Claim.UNDONE, (_, residual):
                return Unapplied(residual=residual, found=Found.CREATED, removed=True)
            case None, Claim.RELEASED, (_, residual):
                return Unapplied(residual=residual, found=Found.CREATED, removed=False)
            case _:
                raise Unknown(f"move {entry} is still matched against {invoice}: {found}, {claim}")

    def _fenced(
        self, op: Literal["apply", "unapply"], applied: str, **asked: Any
    ) -> tuple[Claim | None, Claim]:
        """`FENCE`'s answer for `op` on the apply keyed `applied`: the claim the key held, or
        `None` when this call landed, and the claim the key holds after the call."""
        context = {"op": op, "name": name_of(applied, self.books), **asked}
        claims = {claim.value for claim in Claim}
        match self.transport.call("ir.actions.server", "run", [self._fence()], context=context):
            case {"found": "created", "claim": str(claim)} if claim in claims:
                return None, Claim(claim)
            case {"found": str(found), "claim": str(claim)} if {found, claim} <= claims:
                return Claim(found), Claim(claim)
            case unexpected:
                raise Unknown(f"the fence answered {unexpected!r}")

    def _fence(self) -> int:
        """The id of a server action holding exactly `FENCE`, created when none does, so an
        action edited in Odoo, or one an adapter with other code created, is never run."""
        domain = [("name", "=", FENCE_NAME), ("code", "=", FENCE)]
        if held := self.transport.call("ir.actions.server", "search", domain):
            return min(held)
        (model,) = self.transport.call("ir.model", "search", [("model", "=", "account.move")])
        action = {"name": FENCE_NAME, "model_id": model, "state": "code", "code": FENCE}
        return self.transport.call("ir.actions.server", "create", action)


def _credit(move: Mapping[str, Any]) -> bool:
    """Whether a move credits a customer's account: a memo, or a payment's entry."""
    match move:
        case {"move_type": "out_refund"} | {
            "move_type": "entry",
            "origin_payment_id": [int(), *_],
        }:
            return True
        case _:
            return False


def _undone(entry: int, invoice: int) -> Refused:
    return Refused(reason="the key names an apply since undone", about=_moves(entry, invoice))


def _unmatchable(entry: int, lines: list[int], invoice: int, against: list[int]) -> Refused:
    return Refused(
        reason="an apply matches one receivable line against one or more",
        about=_moves(entry, invoice) | {"lines": str(len(lines)), "against": str(len(against))},
    )


def _is_day(text: str) -> bool:
    """Whether `text` is a calendar day in ISO form."""
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _moves(entry: int | None = None, invoice: int | None = None) -> dict[str, str]:
    """The `about` of a refusal naming an entry, an invoice, or both, by move id."""
    named = {"entry": entry, "invoice": invoice}
    return {role: str(move) for role, move in named.items() if move is not None}


def _ids(values: Iterable[Any]) -> list[int]:
    """The ids of many-to-one values, which Odoo reads as `[id, name]`."""
    return [value[0] for value in values if value]
