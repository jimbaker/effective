"""A value's deterministic normal form and its content hash, the one canonicalizer behind the
durable boundaries: what record and replay agree on across processes. It imports only leaves of
`effective`, so a module that loads while `effective.api` is still loading
(`effective.config.combinator`) can digest a value."""

import hashlib
import json
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from copy import copy
from dataclasses import fields, is_dataclass
from decimal import Decimal
from io import IOBase
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

from effective.markdown import plain
from effective.refusals import CompositionRefused


def canonical_form(value: Any) -> Any:
    """The deterministic normal form of `value`, the same in every process and under every
    `PYTHONHASHSEED`. `to_jsonable_python` writes a set as a list in hash-iteration order, which
    differs between processes, so a value holding a set would serialize differently after a
    worker dies and a fresh one resumes its run.

    | the value          | its form                                       |
    |--------------------|------------------------------------------------|
    | a set or frozenset | its items' forms, sorted by their JSON         |
    | a list or tuple    | its items' forms, in order                     |
    | a pydantic model   | its Python dump's form, so set fields sort     |
    | a dataclass        | `to_jsonable_python`'s form, its sets in order |
    | anything else      | `to_jsonable_python`'s form                    |

    A dataclass holding no set, or only sets of one item, so keeps the key `to_jsonable_python`
    gives it. `content_digest` hashes this form, and `effective.code.canonical`, the sandbox's
    checkpoint form, wraps it and writes its leaves as JSON, so record and replay agree on a set
    and the `run_code` re-bind fingerprint agrees across processes."""
    match value:
        case BaseModel():
            return canonical_form(_dumped(value))
        case _ if is_dataclass(value) and not isinstance(value, type):
            return to_jsonable_python(_prepared(value))
        case dict():
            return {k: canonical_form(v) for k, v in value.items()}
        case set() | frozenset():
            elems = [canonical_form(v) for v in value]
            return sorted(elems, key=lambda e: json.dumps(e, sort_keys=True, default=str))
        case list() | tuple():
            return [canonical_form(v) for v in value]
        case _:
            return to_jsonable_python(value)


def _dumped(model: BaseModel) -> Any:
    """`model`'s Python dump, or its JSON dump where that raises, as it does for a set of models:
    the dictionaries it makes of them do not hash."""
    ordered = _prepared(model)
    try:
        return ordered.model_dump(mode="python")
    except TypeError:
        return ordered.model_dump(mode="json")


class _OrderedSet(set[Any]):
    """A set that iterates in the order it was given."""

    def __init__(self, items: Sequence[Any]) -> None:
        super().__init__(items)
        self._items = tuple(items)

    def __iter__(self) -> Iterator[Any]:
        return iter(self._items)


class _OrderedFrozenSet(frozenset[Any]):
    """A frozen set that iterates in the order it was given."""

    _items: tuple[Any, ...]

    def __new__(cls, items: Sequence[Any]) -> _OrderedFrozenSet:
        made = super().__new__(cls, items)
        made._items = tuple(items)
        return made

    def __iter__(self) -> Iterator[Any]:
        return iter(self._items)


def _as_held(value: Any) -> Any:
    return value


def _prepared(value: Any, leaf: Callable[[Any], Any] = _as_held) -> Any:
    """`value` as one dump of it reads the same in every process: each set iterates in the order of
    its items' JSON, and each value is first what `leaf` makes of it. Pydantic then serializes
    what it is given once, every field by its own serializer, and nothing is mended afterwards.

    Only what holds a changed value is copied, and the copy keeps its type, since a serializer may
    read it. A field its model keeps out of the dump is left as it stands.

    It relies on each serializer to read its value and leave it as it was, and to write an equal
    value alike each time."""
    value = leaf(value)

    def inside(item: Any) -> Any:
        return _prepared(item, leaf)

    match value:
        case set() | frozenset():
            items = sorted(map(inside, value), key=_by_json)
            return _OrderedSet(items) if isinstance(value, set) else _OrderedFrozenSet(items)
        case BaseModel():
            return _model_prepared(value, inside)
        case _ if is_dataclass(value) and not isinstance(value, type):
            return _dataclass_prepared(value, inside)
        case dict():
            return value | changed if (changed := _changed(value, inside)) else value
        case list() | tuple() | deque():
            return _sequence_prepared(value, inside)
        case _:
            return value


def _model_prepared(model: BaseModel, inside: Callable[[Any], Any]) -> BaseModel:
    kept_out = {name for name, field in type(model).model_fields.items() if field.exclude}
    held = vars(model) | (model.model_extra or {})
    changed = _changed({k: v for k, v in held.items() if k not in kept_out}, inside)
    if not changed:
        return model
    copied = model.model_copy()  # its `update` would mark a default as set
    for own in (vars(copied), copied.model_extra or {}):
        own.update({name: item for name, item in changed.items() if name in own})
    return copied


def _dataclass_prepared(value: Any, inside: Callable[[Any], Any]) -> Any:
    held = {f.name: getattr(value, f.name) for f in fields(value) if hasattr(value, f.name)}
    if not (changed := _changed(held, inside)):
        return value
    copied = object.__new__(type(value))
    getattr(copied, "__dict__", {}).update(getattr(value, "__dict__", {}))
    for name, item in (held | changed).items():
        object.__setattr__(copied, name, item)
    return copied


def _sequence_prepared(value: Any, inside: Callable[[Any], Any]) -> Any:
    items = list(map(inside, value))
    if all(new is old for new, old in zip(items, value, strict=True)):
        return value
    if isinstance(value, deque):
        copied = copy(value)  # with its bound, and its own type
        copied.clear()
        copied.extend(items)
        return copied
    make = getattr(value, "_make", type(value))  # a named tuple takes its fields apart
    return make(items)


def _changed(held: dict[Any, Any], inside: Callable[[Any], Any]) -> dict[Any, Any]:
    """The entries of `held` that `inside` gives as another object."""
    return {name: new for name, old in held.items() if (new := inside(old)) is not old}


def _by_json(item: Any) -> str:
    return json.dumps(to_jsonable_python(item), sort_keys=True, default=str)


def _refuse_lossy(value: Any) -> Any:
    """A leaf for `_prepared` that raises `ValueError` for a mapping with two keys that JSON writes
    alike, which would lose one."""
    if isinstance(value, dict) and len(to_jsonable_python(dict.fromkeys(value))) < len(value):
        raise ValueError("a mapping with two keys that JSON writes alike")
    return value


def _refuse_iterators(value: Any, what: str, at: str) -> None:
    """Refuse `what` when the value it holds at `at` is an iterator, or holds one, before anything
    reads it: an iterator is empty after its first reading, and an op's values are read again by an
    approver, the engine that records it, and a retry. The refusal says where the iterator is, what
    it is, and what to pass.

    A field that its model keeps out of the dump is not looked at."""
    if (found := _iterator_in(value, at, ())) is None:
        return
    where, iterator = found
    instead = (
        "pass its path, and open it in the tool"
        if isinstance(iterator, IOBase)
        else "pass list(...) of it"
    )
    raise CompositionRefused(
        plain(
            t"{what} cannot hold an iterator: {where} is a {type(iterator).__name__}, which is "
            t"empty once it is read, so an approver or a retry would find nothing in it. "
            t"Where the op is made, {instead}."
        )
    )


def _iterator_in(value: Any, at: str, within: tuple[int, ...]) -> tuple[str, Any] | None:
    """The first iterator in `value`, and the expression that reaches it from `at`. `within` is the
    ids of what encloses `value`, which a value that holds itself leads back to."""
    if isinstance(value, Iterator):
        return at, value
    if id(value) in within:
        return None
    inside = (_iterator_in(item, at + step, (*within, id(value))) for step, item in _items(value))
    return next((found for found in inside if found is not None), None)


def _items(value: Any) -> Iterable[tuple[str, Any]]:
    """What `value` holds, each with the expression that reaches it from `value`."""
    match value:
        case BaseModel():
            known = type(value).model_fields
            held = vars(value) | (value.model_extra or {})
            return [
                (plain(t".{name}"), item)
                for name, item in held.items()
                if name not in known or not known[name].exclude
            ]
        case _ if is_dataclass(value) and not isinstance(value, type):
            return [
                (plain(t".{f.name}"), getattr(value, f.name))
                for f in fields(value)
                if hasattr(value, f.name)
            ]
        case dict():
            return [(plain(t"[{key!r}]"), item) for key, item in value.items()]
        case list() | tuple() | deque() | set() | frozenset():
            return [(plain(t"[{i}]"), item) for i, item in enumerate(value)]
        case _:
            return ()


def stored_number(literal: str) -> int | float:
    """The number a store reads back for a float written as `literal`: Postgres's `jsonb` keeps no
    sign on a zero, and reads one with no fraction digits (`1e+16`) as an integer. SQLite's engine
    reads its JSON the same way."""
    exact = Decimal(literal)
    match exact.as_tuple().exponent:
        case int(exponent) if exponent >= 0:
            return int(exact)
        case _:
            return 0.0 if exact.is_zero() else float(literal)


def by_stored_key(members: dict[str, Any]) -> dict[str, Any]:
    """An object's members in the order Postgres's `jsonb` keeps them, shorter keys first and then
    by their UTF-8 bytes."""
    return dict(sorted(members.items(), key=lambda member: _stored_key(member[0])))


def _stored_key(key: str) -> tuple[int, bytes]:
    encoded = key.encode()
    return len(encoded), encoded


def as_stored(form: Any) -> Any:
    """A JSON form as a store reads it back: each number as `stored_number` gives it, and each
    object's members in the order `by_stored_key` gives them."""
    match form:
        case float():
            return stored_number(repr(form))
        case dict():
            return by_stored_key({name: as_stored(item) for name, item in form.items()})
        case list():
            return [as_stored(item) for item in form]
        case _:
            return form


def content_digest(value: Any) -> str:
    """A deterministic content hash of a JSON-able value: the basis for a content-addressed
    artifact id and a collision-free ``StoreArtifact`` key.

    The value's ``canonical_form``, written as sorted-key JSON, then a truncated sha256.
    ``default=str`` keeps it total for leaves JSON cannot encode directly. Two by-design
    coincidences follow from JSON's type set, harmless unless a caller mixes the types under one
    content_type: ``tuple``/``list`` and ``int``/``str`` dict keys collapse (JSON has neither
    tuples nor non-string keys), and ``bytes b'x'`` hashes as ``str 'x'`` (``to_jsonable_python``
    decodes bytes)."""
    canonical = json.dumps(
        canonical_form(value), sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]
