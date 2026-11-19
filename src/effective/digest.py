"""A value's deterministic normal form and its content hash, the one canonicalizer behind the
durable boundaries: what record and replay agree on across processes. A leaf, importing no other
`effective` module, so a module that loads while `effective.api` is still loading
(`effective.config.combinator`) can digest a value."""

import hashlib
import json
from dataclasses import fields, is_dataclass
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_jsonable_python


def canonical_form(value: Any) -> Any:
    """The deterministic normal form of `value`, the same in every process and under every
    `PYTHONHASHSEED`. `to_jsonable_python` writes a set as a list in hash-iteration order, which
    differs between processes, so a value holding a set would serialize differently after a
    worker dies and a fresh one resumes its run.

    | the value                              | its form                                      |
    |----------------------------------------|-----------------------------------------------|
    | a set or frozenset                     | its items' forms, sorted by their JSON        |
    | a list or tuple                        | its items' forms, in order                    |
    | a pydantic model                       | its Python dump's form, so set fields sort    |
    | a dataclass declaring no serializer    | `to_jsonable_python`'s form, set lists sorted |
    | a dataclass serializing itself (`Key`) | `to_jsonable_python`'s form                   |
    | anything else                          | `to_jsonable_python`'s form                   |

    A dataclass holding no set, or only sets of one item, so keeps the key `to_jsonable_python`
    gives it. `content_digest` hashes this form, and `effective.code.canonical`, the sandbox's
    checkpoint form, wraps it and writes its leaves as JSON, so record and replay agree on a set
    and the `run_code` re-bind fingerprint agrees across processes."""
    match value:
        case BaseModel():
            return canonical_form(value.model_dump(mode="python"))
        case _ if _plain_dataclass(value):
            return _sets_sorted(value, to_jsonable_python(value))
        case dict():
            return {k: canonical_form(v) for k, v in value.items()}
        case set() | frozenset():
            elems = [canonical_form(v) for v in value]
            return sorted(elems, key=lambda e: json.dumps(e, sort_keys=True, default=str))
        case list() | tuple():
            return [canonical_form(v) for v in value]
        case _:
            return to_jsonable_python(value)


def _sets_sorted(value: Any, form: Any) -> Any:
    """`form`, the `to_jsonable_python` form of `value`, with each list it made of a set sorted as
    `canonical_form` sorts a set. The walk follows `value` and `form` together, and keeps `form`
    wherever the two do not line up, as where a serializer reshaped a value.

    A set's list is in the set's iteration order, which this process repeats, so its items pair
    with the set's."""
    match value, form:
        case set() | frozenset(), list() if len(value) == len(form):
            items = [_sets_sorted(item, shown) for item, shown in zip(value, form, strict=True)]
            return sorted(items, key=lambda e: json.dumps(e, sort_keys=True, default=str))
        case BaseModel(), dict():
            # The model's Python dump keys its fields as its JSON form does, aliases included,
            # and keeps its sets as sets.
            return _sets_sorted(value.model_dump(mode="python"), form)
        case _, dict() if _plain_dataclass(value):
            names = {f.name for f in fields(value)}
            return {
                k: _sets_sorted(getattr(value, k), shown) if k in names else shown
                for k, shown in form.items()
            }
        case dict(), dict():
            by_text = {_key_text(k): item for k, item in value.items()}
            return {
                k: _sets_sorted(by_text[k], shown) if k in by_text else shown
                for k, shown in form.items()
            }
        case list() | tuple(), list() if len(value) == len(form):
            return [_sets_sorted(item, shown) for item, shown in zip(value, form, strict=True)]
        case _:
            return form


def _key_text(key: Any) -> Any:
    """A dict key as `to_jsonable_python` renders it."""
    return next(iter(to_jsonable_python({key: None})))


def _plain_dataclass(value: Any) -> bool:
    """A dataclass instance whose fields `to_jsonable_python` would dump as they stand: its class
    declares no serialization of its own."""
    kind = type(value)
    return (
        is_dataclass(value)
        and not isinstance(value, type)
        and not hasattr(kind, "__get_pydantic_core_schema__")
        and not hasattr(kind, "__pydantic_serializer__")
    )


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
