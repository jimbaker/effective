"""A scripted Odoo: the calls the ERP port's Odoo adapter makes, answered in memory as Odoo 20
answers them.

| call                                     | what it does, as Odoo does                     |
|------------------------------------------|------------------------------------------------|
| `load` of a customer                     | creates it, or writes the one its name holds   |
| `load` with no key                       | creates a draft                                |
| `load` under a new key                   | creates a draft and the key                    |
| `load` under a key whose move is a draft | appends the row's line to it                   |
| `load` under a key whose move is posted  | refuses, as data                               |
| `load` of a row that does not validate   | refuses, as data, and writes nothing           |
| `action_post` of a draft                 | posts it, on the first open day if locked      |
| `action_post` of a reversal              | also matches it against an open original       |
| `unlink` of a move                       | removes a draft, and refuses a posted move     |
| `create` of a key                        | holds it, and refuses a module and name held   |
| `create` of a server action              | holds its name and code                        |
| `run` of the fence action                | answers as `FENCE` does, in one transaction    |
| `js_assign_outstanding_line`             | matches an entry line, as a person does        |
| `run` of an action holding other code    | raises, since only `FENCE`'s semantics run     |

`KeptOdoo` keeps a scripted Odoo's books in a file, so each process a deployment runs, a worker
or the server, reads and writes the same books: a call reads them, is answered, and writes them
back, under a lock on the directory that holds the file, as one transaction.

The fence's run is `FENCE`'s semantics written in Python; its text is run by the live Odoo only,
which the live arm exercises. One lock serializes every call, so a call is one transaction under
threads, as a database makes it, and a call's arguments marshal as XML-RPC's do. A move carries one
receivable line per installment of its terms, a debit for an invoice and a credit for a memo or a
payment; a search answers in id order.
"""

import fcntl
import os
import xmlrpc.client
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from itertools import count
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Any

from pydantic import BaseModel, ConfigDict

from ..cases import Case
from .odoo import FENCE, MODULE, Claim, OdooErp
from .port import Unknown

DEBIT = {"out_invoice"}
"""The move types whose receivable line is a debit."""

READS = frozenset({"search", "search_read", "search_count", "read"})
"""The methods that answer from the books and change nothing; every other method writes."""

LINES = 100
"""A receivable line's id is its move's id times this, plus its installment's index."""


@dataclass
class _Move:
    id: int
    kind: str
    partner: int
    date: str
    ref: str
    lines: list[Decimal]
    state: str = "draft"
    reverses: int | None = None
    narration: str = ""
    due: str | None = None
    origin: str = ""
    terms: tuple[Decimal, ...] = (Decimal(1),)
    """The share of the total each installment's receivable line carries."""

    @property
    def receivables(self) -> dict[int, Decimal]:
        """Each receivable line's amount by its id; the last installment takes the rounding."""
        total, ids = (
            sum(self.lines, Decimal(0)),
            [self.id * LINES + i for i in range(len(self.terms))],
        )
        shares = [(total * share).quantize(Decimal("0.01")) for share in self.terms[:-1]]
        return dict(zip(ids, [*shares, total - sum(shares, Decimal(0))], strict=True))

    @property
    def debit(self) -> bool:
        return self.kind in DEBIT


def _is_day(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


class NotAnswered(Unknown):
    """A call the scripted Odoo refuses, as a live one would: the model, the method and what
    it was given."""

    def __init__(self, model: str, method: str, given: object = None) -> None:
        super().__init__(model, method, given)
        self.model, self.method, self.given = model, method, given

    def __str__(self) -> str:
        return f"the scripted Odoo does not answer {self.model}.{self.method} with {self.given!r}"


@dataclass
class Partner:
    """A customer, with the name of the books it was opened in, or none."""

    name: str
    ref: str


@dataclass
class _Payment:
    """A customer's payment: a draft until posted, then `paid`, with the move it posted."""

    id: int
    partner: int
    amount: Decimal
    date: str
    memo: str
    reference: str
    state: str = "draft"
    move: int | None = None


@dataclass
class _Match:
    id: int
    debit: int
    credit: int
    amount: Decimal


def _refused(message: str) -> dict[str, Any]:
    return {"ids": False, "messages": [{"type": "error", "message": message}], "nextrow": 0}


def _holds(row: Mapping[str, Any], domain: Sequence[tuple[str, str, Any]]) -> bool:
    def value(field: str) -> Any:
        match row.get(field):
            case [int(id), str()]:
                return id
            case other:
                return other

    def term(field: str, op: str, wanted: Any) -> bool:
        match op:
            case "=":
                return value(field) == wanted
            case "in":
                return value(field) in wanted
            case "!=":
                return value(field) != wanted
            case "ilike":
                return str(wanted).lower() in str(value(field)).lower()
            case _:
                raise Unknown(f"the scripted Odoo has no domain operator {op!r}")

    return all(term(*clause) for clause in domain)


@dataclass
class ScriptedOdoo:
    partners: dict[int, Partner] = field(default_factory=dict)
    moves: dict[int, _Move] = field(default_factory=dict)
    matches: dict[int, _Match] = field(default_factory=dict)
    keys: dict[str, int] = field(default_factory=dict)
    named: dict[str, dict[str, int]] = field(default_factory=dict)
    """Each other module's `ir.model.data` names, such as an issued invoice's document claim."""
    models: dict[tuple[str, str], str] = field(default_factory=dict)
    """The model each claim names, by its module and name, when it is not a move."""
    claim_ids: dict[tuple[str, str], int] = field(default_factory=dict)
    """Each claim's `ir.model.data` id, by its module and name, fixed when it is first read."""
    payments: dict[int, _Payment] = field(default_factory=dict)
    claims: dict[tuple[Claim, str], int] = field(default_factory=dict)
    """The invoice each claim on an apply's key was written for, by what it records and the
    key's name."""
    holds: set[tuple[str, int]] = field(default_factory=set)
    """Each match an applied key holds, by the key's name and the match."""
    actions: dict[int, dict[str, Any]] = field(default_factory=dict)
    locked: str | None = None
    """The last day of the locked periods."""
    documents: dict[str, int] = field(default_factory=dict)
    ids: count[int] = field(default_factory=lambda: count(1))
    lock: Lock = field(default_factory=Lock, repr=False, compare=False)

    @classmethod
    def seeded(cls, cases: Iterable[Case]) -> ScriptedOdoo:
        """Each case's books: its customer, its posted invoice, and its posted payment."""
        odoo = cls()
        for case in cases:
            invoice, payment = case.invoice, case.payment
            partner = next(odoo.ids)
            odoo.partners[partner] = Partner(invoice.customer, "")
            move = odoo.posted("out_invoice", partner, invoice.issued, invoice.id, invoice.amount)
            paid = odoo.posted("entry", partner, payment.received, payment.id, payment.amount)
            odoo.documents |= {invoice.id: move, payment.id: paid}
        return odoo

    def erp(self) -> OdooErp:
        return OdooErp(self, self.documents)

    def posted(
        self,
        kind: str,
        partner: int,
        day: str,
        ref: str,
        amount: Decimal,
        terms: tuple[Decimal, ...] = (Decimal(1),),
    ) -> int:
        move = _Move(next(self.ids), kind, partner, day, ref, [amount], "posted", terms=terms)
        self.moves[move.id] = move
        return move.id

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        xmlrpc.client.dumps((list(args), kwargs), allow_none=True)
        with self.lock:
            match model, method, args:
                case "ir.actions.server", "run", ([int(action)],):
                    return self._run(action, kwargs.get("context", {}))
                case _, str(read), _ if read in READS:
                    if set(kwargs) - {"order", "limit"} or kwargs.get("order", "id") != "id":
                        raise Unknown(f"the scripted Odoo answers in id order only, not {kwargs}")
                    found = self._query(model, method, args)
                    limit = kwargs.get("limit")
                    return found[:limit] if limit and isinstance(found, list) else found
                case _:
                    return self._write(model, method, args)

    def _run(self, action: int, ask: Mapping[str, Any]) -> dict[str, str]:
        if self.actions.get(action, {}).get("code") != FENCE:
            raise Unknown(
                f"the scripted Odoo runs no code but FENCE, and action {action} holds other"
            )
        name, invoice, line = ask["name"], ask["invoice"], ask["line"]
        owed = self.moves[invoice].receivables
        joins = self._joins(line, owed)
        held = [claim for claim in Claim if (claim, name) in self.claims]
        ended = [claim for claim in held if claim in {Claim.UNDONE, Claim.RELEASED}]
        mine: Claim = Claim.APPLIED
        found: str
        if ended:
            found = ended[0]
        elif held and ask["op"] == "apply":
            found = held[0]
        elif ask["op"] == "unapply":
            mine, found = self._release(name, joins), "created"
        elif joins:
            found = Claim.APPLIED
        elif self._owes(invoice) and self._residual(line):
            for receivable in owed:
                self._assign(receivable, line)
            joins, found = self._joins(line, owed), "created"
        else:
            mine = found = Claim.REFUSED
        if found not in held:
            self.claims[mine, name] = invoice
            if mine is Claim.APPLIED:
                self.holds |= {(name, id) for id in joins}
        return {"found": str(found), "claim": str(found if found in held else mine)}

    def _joins(self, line: int, owed: Iterable[int]) -> list[int]:
        """The matches joining `line` to any of the lines `owed`."""
        return [
            m.id
            for m in self.matches.values()
            if line in (m.debit, m.credit) and {m.debit, m.credit} & set(owed)
        ]

    def _release(self, name: str, joins: Collection[int]) -> Claim:
        """Release the holds of the key `name` on `joins`, removing each match no other key
        holds, and the claim that records which."""
        released = {(key, id) for key, id in self.holds if key == name and id in joins}
        self.holds -= released
        kept = {id for _, id in self.holds}
        removed = [id for _, id in released if id not in kept]
        for id in removed:
            self._unmatch(id)
        return Claim.UNDONE if removed else Claim.RELEASED

    def _unmatch(self, match: int) -> None:
        """Remove a match, and every hold on it, as Odoo deletes a record's external ids."""
        del self.matches[match]
        self.holds = {(key, id) for key, id in self.holds if id != match}

    def _owes(self, invoice: int) -> Decimal:
        return sum((self._residual(line) for line in self.moves[invoice].receivables), Decimal(0))

    def _write(self, model: str, method: str, args: Sequence[Any]) -> Any:
        match model, method, args:
            case "account.move", str(), _:
                return self._write_move(method, args)
            case "ir.model.data", str(), _:
                return self._write_claims(method, args)
            case "account.payment", str(), _:
                return self._write_payment(method, args)
            case "res.partner", "load", (
                ["id", "name", "ref"],
                [[str(held), str(name), str(ref)]],
            ):
                return self._load_partner(held, Partner(name, ref))
            case "ir.actions.server", "create", ({"name": str(), "code": str()} as action,):
                id = next(self.ids)
                self.actions[id] = {"id": id, **action}
                return id
            case _:
                raise Unknown(f"the scripted Odoo does not answer {model}.{method}")

    def _write_move(self, method: str, args: Sequence[Any]) -> Any:
        match method, args:
            case "unlink", ([*moves],):
                return self._unlink(moves)
            case "load", (fields, [row]):
                return self._load(dict(zip(fields, row, strict=True)))
            case "js_assign_outstanding_line", ([invoice], int(line)):
                for receivable in self.moves[invoice].receivables:
                    self._assign(receivable, line)
                return True
            case "action_post", ([*moves],):
                for move in moves:
                    self._post(self.moves[move])
                return False
            case _:
                raise NotAnswered("account.move", method)

    def _unlink(self, moves: Sequence[int]) -> bool:
        if missing := [move for move in moves if move not in self.moves]:
            raise Unknown(f"Record does not exist or has been deleted: {missing}")
        if any(self.moves[move].state != "draft" for move in moves):
            raise Unknown("You cannot delete an entry which has been posted once.")
        for move in moves:
            del self.moves[move]
        self._unclaim("account.move", moves)
        return True

    def _unclaim(self, model: str, records: Sequence[int]) -> None:
        """Delete the claims naming deleted records, as Odoo does."""
        for module, names in ((MODULE, self.keys), *self.named.items()):
            for name in [n for n, held in names.items() if held in records]:
                if self.models.get((module, name), "account.move") == model:
                    del names[name]
                    self.claim_ids.pop((module, name), None)

    def _write_payment(self, method: str, args: Sequence[Any]) -> Any:
        match method, args:
            case "create", (dict() as values,):
                return self._pay(values)
            case "action_post", ([*payments],):
                for payment in payments:
                    self._post_payment(self.payments[payment])
                return False
            case "unlink", ([*payments],):
                return self._unlink_payments(payments)
            case _:
                raise NotAnswered("account.payment", method)

    def _pay(self, values: Mapping[str, Any]) -> int:
        match values:
            case {
                "payment_type": "inbound",
                "partner_type": "customer",
                "partner_id": int(partner),
                "amount": float() | int() as amount,
                "date": str(day),
                "memo": str(memo),
                "payment_reference": str(reference),
            } if partner in self.partners and _is_day(day):
                payment = _Payment(
                    next(self.ids), partner, Decimal(str(amount)), day, memo, reference
                )
                self.payments[payment.id] = payment
                return payment.id
            case _:
                raise NotAnswered("account.payment", "create", dict(values))

    def _post_payment(self, payment: _Payment) -> None:
        if payment.state != "draft":
            raise NotAnswered(
                "account.payment", "action_post", {"id": payment.id, "state": payment.state}
            )
        payment.move = self.posted(
            "entry", payment.partner, payment.date, payment.memo, payment.amount
        )
        payment.state = "paid"

    def _unlink_payments(self, payments: Sequence[int]) -> bool:
        if missing := [p for p in payments if p not in self.payments]:
            raise NotAnswered("account.payment", "unlink", {"missing": missing})
        if any(self.payments[p].state != "draft" for p in payments):
            raise Unknown("You cannot delete a payment which has been posted.")
        for payment in payments:
            del self.payments[payment]
        self._unclaim("account.payment", payments)
        return True

    def _write_claims(self, method: str, args: Sequence[Any]) -> Any:
        match method, args:
            case "create", (
                {"module": str(module), "name": str(name), "res_id": int(record)} as claim,
            ):
                return self._claim(module, name, record, claim.get("model", "account.move"))
            case "unlink", ([*records],):
                return self._unlink_claims(records)
            case _:
                raise NotAnswered("ir.model.data", method, list(args))

    def _claim_id(self, module: str, name: str) -> int:
        return self.claim_ids.setdefault((module, name), next(self.ids))

    def _unlink_claims(self, records: Sequence[int]) -> bool:
        for (module, name), record in list(self.claim_ids.items()):
            if record in records:
                held = self.keys if module == MODULE else self.named.get(module, {})
                held.pop(name, None)
                self.models.pop((module, name), None)
                del self.claim_ids[(module, name)]
        return True

    def _claim(self, module: str, name: str, record: int, model: str) -> int:
        held = self.keys if module == MODULE else self.named.setdefault(module, {})
        if name in held:
            raise Unknown(f"Key (module, name)=({module}, {name}) already exists.")
        held[name] = record
        self.models[(module, name)] = model
        self.claim_ids[(module, name)] = next(self.ids)
        return record

    def _query(self, model: str, method: str, args: Sequence[Any]) -> Any:
        rows = self._rows(model)
        match method, args:
            case "search", (domain,):
                return [row["id"] for row in rows if _holds(row, domain)]
            case "search_read", (domain, *_):
                return [row for row in rows if _holds(row, domain)]
            case "search_count", (domain,):
                return sum(1 for row in rows if _holds(row, domain))
            case "read", (ids, *_):
                by_id = {row["id"]: row for row in rows}
                if missing := [id for id in ids if id not in by_id]:
                    raise Unknown(f"{model} {missing} does not exist")
                return [by_id[id] for id in ids]
            case _:
                raise Unknown(f"the scripted Odoo does not answer {model}.{method}{args}")

    def _rows(self, model: str) -> list[dict[str, Any]]:
        match model:
            case "account.move":
                return [self._move_row(move) for move in self.moves.values()]
            case "account.move.line":
                return [
                    self._line_row(move, line)
                    for move in self.moves.values()
                    for line in move.receivables
                ]
            case "account.partial.reconcile":
                return [
                    {
                        "id": match.id,
                        "debit_move_id": [match.debit, ""],
                        "credit_move_id": [match.credit, ""],
                    }
                    for match in self.matches.values()
                ]
            case "ir.model.data":
                held = [(MODULE, name, move) for name, move in self.keys.items()]
                held += [
                    (module, name, move)
                    for module, names in self.named.items()
                    for name, move in names.items()
                ]
                held += [(str(kind), name, move) for (kind, name), move in self.claims.items()]
                return [
                    {"id": self._claim_id(module, name), "module": module, "name": name}
                    | {"res_id": record, "model": self.models.get((module, name), "account.move")}
                    for module, name, record in held
                ]
            case "account.payment":
                return [self._payment_row(payment) for payment in self.payments.values()]
            case "account.journal":
                return [{"id": 1, "type": "bank", "name": "Bank"}]
            case "res.partner":
                return [
                    {"id": id, "name": partner.name, "ref": partner.ref}
                    for id, partner in self.partners.items()
                ]
            case "ir.model":
                return [{"id": 1, "model": "account.move"}]
            case "ir.actions.server":
                return list(self.actions.values())
            case _:
                raise Unknown(f"the scripted Odoo has no model {model}")

    def _payment_row(self, payment: _Payment) -> dict[str, Any]:
        return {
            "id": payment.id,
            "state": payment.state,
            "payment_type": "inbound",
            "partner_id": [payment.partner, self.partners[payment.partner].name],
            "amount": float(payment.amount),
            "date": payment.date,
            "memo": payment.memo,
            "payment_reference": payment.reference,
            "move_id": [payment.move, payment.memo] if payment.move is not None else False,
            "journal_id": [1, "Bank"],
        }

    def _move_row(self, move: _Move) -> dict[str, Any]:
        return {
            "id": move.id,
            "move_type": move.kind,
            "partner_id": [move.partner, self.partners[move.partner].name],
            "state": move.state,
            "date": move.date,
            "invoice_date": move.date,
            "invoice_date_due": move.due or move.date,
            "ref": move.ref,
            "narration": move.narration,
            "invoice_origin": move.origin or False,
            "amount_total": float(sum(move.lines)),
            "reversed_entry_id": [move.reverses, ""] if move.reverses else False,
            "origin_payment_id": [move.id, move.ref] if move.kind == "entry" else False,
        }

    def _line_row(self, move: _Move, line: int) -> dict[str, Any]:
        residual = self._residual(line)
        return {
            "id": line,
            "move_id": [move.id, move.ref],
            "account_id.account_type": "asset_receivable",
            "amount_residual": float(residual if move.debit else -residual),
            "reconciled": not residual,
            "matched_debit_ids": [m.id for m in self.matches.values() if m.credit == line],
            "matched_credit_ids": [m.id for m in self.matches.values() if m.debit == line],
        }

    def _residual(self, line: int) -> Decimal:
        matched = (m.amount for m in self.matches.values() if line in (m.debit, m.credit))
        return self.moves[line // LINES].receivables[line] - sum(matched, Decimal(0))

    def _load_partner(self, held: str, partner: Partner) -> dict[str, Any]:
        module, name = held.split(".", 1)
        loaded = self.named.get(module, {}).get(name)
        if loaded is None:
            loaded = next(self.ids)
            self._claim(module, name, loaded, "res.partner")
        self.partners[loaded] = partner
        return {"ids": [loaded], "messages": [], "nextrow": 0}

    def _load(self, row: Mapping[str, str]) -> dict[str, Any]:
        name = row["id"].split(".", 1)[1] if row.get("id") else None
        due = row.get("invoice_date_due") or None
        try:
            date.fromisoformat(row["invoice_date"])
            if due is not None:
                date.fromisoformat(due)
            amount = Decimal(row["invoice_line_ids/price_unit"])
        except ValueError, InvalidOperation:
            return _refused("the date or the amount does not validate")
        partner, reverses = int(row["partner_id/.id"]), row["reversed_entry_id/.id"]
        if partner not in self.partners or (reverses and int(reverses) not in self.moves):
            return _refused("No matching record found for database id")
        if name is not None and (held := self.keys.get(name)) is not None:
            move = self.moves[held]
            if move.state == "posted":
                return _refused(
                    "You cannot modify the following readonly fields on the posted move"
                )
            move.lines.append(amount)
            return {"ids": [held], "messages": [], "nextrow": 0}
        move = _Move(
            next(self.ids),
            row["move_type"],
            partner,
            row["invoice_date"],
            row["ref"],
            [amount],
            reverses=int(reverses) if reverses else None,
            narration=row["narration"],
            due=due,
            origin=row["invoice_origin"],
        )
        self.moves[move.id] = move
        if name is not None:
            self.keys[name] = move.id
        return {"ids": [move.id], "messages": [], "nextrow": 0}

    def _post(self, move: _Move) -> None:
        if move.state != "draft":
            raise Unknown(f"The entry (id {move.id}) must be in draft.")
        if self.locked is not None and move.date <= self.locked:
            move.date = (date.fromisoformat(self.locked) + timedelta(days=1)).isoformat()
        move.state = "posted"
        if move.reverses is not None:
            for original in self.moves[move.reverses].receivables:
                for line in move.receivables:
                    self._assign(original, line)

    def _assign(self, one: int, other: int) -> None:
        """Match what the lines `one` and `other` have left, when one is a debit and one a
        credit."""
        if self.moves[one // LINES].debit == self.moves[other // LINES].debit:
            return
        debit, credit = (one, other) if self.moves[one // LINES].debit else (other, one)
        if amount := min(self._residual(debit), self._residual(credit)):
            match = _Match(next(self.ids), debit, credit, amount)
            self.matches[match.id] = match


class _Kept(BaseModel):
    """A scripted Odoo's books as its file holds them: each map keyed by a pair as a list of
    pairs, and the next id it would give."""

    model_config = ConfigDict(extra="forbid")
    partners: dict[int, Partner]
    moves: dict[int, _Move]
    matches: dict[int, _Match]
    keys: dict[str, int]
    named: dict[str, dict[str, int]]
    models: list[tuple[tuple[str, str], str]]
    claim_ids: list[tuple[tuple[str, str], int]]
    payments: dict[int, _Payment]
    claims: list[tuple[tuple[Claim, str], int]]
    holds: list[tuple[str, int]]
    actions: dict[int, dict[str, Any]]
    locked: str | None
    documents: dict[str, int]
    next_id: int

    @classmethod
    def of(cls, odoo: ScriptedOdoo) -> _Kept:
        next_id = next(odoo.ids)
        odoo.ids = count(next_id)
        return cls(
            partners=odoo.partners,
            moves=odoo.moves,
            matches=odoo.matches,
            keys=odoo.keys,
            named=odoo.named,
            models=list(odoo.models.items()),
            claim_ids=list(odoo.claim_ids.items()),
            payments=odoo.payments,
            claims=list(odoo.claims.items()),
            holds=sorted(odoo.holds),
            actions=odoo.actions,
            locked=odoo.locked,
            documents=odoo.documents,
            next_id=next_id,
        )

    def odoo(self) -> ScriptedOdoo:
        return ScriptedOdoo(
            partners=self.partners,
            moves=self.moves,
            matches=self.matches,
            keys=self.keys,
            named=self.named,
            models=dict(self.models),
            claim_ids=dict(self.claim_ids),
            payments=self.payments,
            claims=dict(self.claims),
            holds=set(self.holds),
            actions=self.actions,
            locked=self.locked,
            documents=self.documents,
            ids=count(self.next_id),
        )


@dataclass(frozen=True)
class KeptOdoo:
    """A scripted Odoo whose books the file `path` keeps, seeded with `cases` when the file is
    first made. Each call reads the books, is answered, and writes them back, under an exclusive
    lock on the directory that holds `path`, so every process naming `path` keeps one set of
    books."""

    path: Path
    cases: tuple[Case, ...]

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        """The call answered on the books as the file holds them, which keep what it wrote only
        when it returns: a call that raises leaves them as they were, as a database rolls back."""
        with self._locked():
            odoo = self._read()
            answered = odoo.call(model, method, *args, **kwargs)
            self._write(odoo)
            return answered

    def erp(self) -> OdooErp:
        """The ERP port on these books."""
        with self._locked():
            documents = dict(self._read().documents)
        return OdooErp(self, documents)

    def _locked(self) -> AbstractContextManager[None]:
        return _locked(self.path.parent)

    def _read(self) -> ScriptedOdoo:
        if not self.path.exists():
            odoo = ScriptedOdoo.seeded(self.cases)
            self._write(odoo)
            return odoo
        return _Kept.model_validate_json(self.path.read_bytes()).odoo()

    def _write(self, odoo: ScriptedOdoo) -> None:
        """Write the books whole, through a file of their own beside them, so a reader never sees
        them half written."""
        with NamedTemporaryFile(
            "wb", dir=self.path.parent, prefix=self.path.name, delete=False
        ) as written:
            staged = Path(written.name)
            try:
                written.write(_Kept.of(odoo).model_dump_json().encode())
            except BaseException:
                written.close()
                staged.unlink(missing_ok=True)
                raise
        try:
            staged.replace(self.path)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise


@contextmanager
def _locked(directory: Path) -> Iterator[None]:
    """An exclusive lock on `directory`, held for the `with`, which it makes if need be."""
    directory.mkdir(parents=True, exist_ok=True)
    held = os.open(directory, os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        yield
    finally:
        os.close(held)
