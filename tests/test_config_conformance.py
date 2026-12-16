"""Conformance: the live `effective.config.combinator` against the Lean model's rows.

`formal/lean/Effective/Config.lean` proves the algebra's laws of a pointwise model,
`formal/lean/Effective/ConfigValue.lean` a value's canonical form, and
`formal/lean/ConfigVectors.lean` evaluates that model on finite configs into
`formal/config_vectors.json`. Each row is an operation (`both`, the Lean model's name for Python's
`union`, over its parts, `over` with its updates in turn, `within`, the canonical form, a record's
key orders, a nested value's field orders, two values bound to one name, `over` on a base with a
family of names) and the outcome the model
gives: the composed config, with each name's schema, value, and history, or every name that refuses
and why. `just formal-vectors-check` shows the file is what the model emits now.

Where several names refuse at once, Python raises the first it meets, so a row accepts any refusal
the model lists for the type raised, except `Undeclared`, which `over` raises before anything else
and names in full. Values compare with each leaf's type, so `True` never passes for `1`. Over the
rows' parts, the tests also check on the live functions that `union` commutes, groups either way,
and that `within` distributes over it.
"""

import hashlib
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from effective.config.combinator import (
    INT,
    Config,
    Conflict,
    Mistyped,
    NameCollision,
    Undeclared,
    digest,
    given,
    list_of,
    optional,
    over,
    path,
    union,
    within,
)
from effective.config.secrets import SecretRef
from effective.handlers.base import content_digest
from effective.ops import CompositionRefused

_VECTORS_PATH = Path(__file__).resolve().parents[1] / "formal" / "config_vectors.json"
VECTORS: list[dict[str, Any]] = json.loads(_VECTORS_PATH.read_text())

# The overlap with `test_config_laws.py` is the design: one model, checked several ways.
pytestmark = pytest.mark.conformance

SCHEMAS = {"int": INT, "optional_int": optional(INT), "list_int": list_of(INT)}
REFUSALS = {
    "mistyped": Mistyped,
    "conflict": Conflict,
    "undeclared": Undeclared,
    "collision": NameCollision,
}


class RepeatedName(ValueError):
    """A row's config lists one name twice, which no `Config` can hold: the model's `lookupF`
    reads the first entry, and a dict would keep the last."""


def _config(entries: list[dict[str, Any]]) -> Config:
    """A config holding exactly these entries, histories included, built past the combinators so
    a row can start from any history."""
    schemas, values, histories = {}, {}, {}
    for entry in entries:
        at = path(entry["name"])
        if at in schemas:
            raise RepeatedName(entry["name"])
        schemas[at] = SCHEMAS[entry["schema"]]
        if "value" in entry:
            values[at] = entry["value"]
            histories[at] = tuple(entry["history"])
    return Config(schemas, values, histories)


def _with_families(entries: list[dict[str, Any]], families: list[dict[str, Any]]) -> Config:
    """A config holding these entries beside these families, each a family's name and its
    members' schema."""
    held = _config(entries)
    declared = {path(family["name"]): SCHEMAS[family["schema"]] for family in families}
    return Config(held.schemas, held.values, held.histories, declared)


def _typed(value: Any) -> Any:
    """A held value with each leaf's type beside it, so `True` and `1` compare unequal."""
    match value:
        case tuple():
            return ("list", tuple(_typed(v) for v in value))
        case Mapping():
            return ("record", tuple(sorted((key, _typed(v)) for key, v in value.items())))
        case _:
            return (type(value).__name__, value)


def _held(config: Config) -> tuple[dict, dict, dict]:
    values = {at: _typed(value) for at, value in config.values.items()}
    return dict(config.schemas), values, dict(config.histories)


def _matches(outcome: dict[str, Any], compose) -> None:
    if "ok" in outcome:
        assert _held(compose()) == _held(_config(outcome["ok"]))
        return
    refusals = outcome["refused"]
    with pytest.raises(CompositionRefused) as raised:
        compose()
    refused = raised.value
    undeclared = sorted(path(r["name"]) for r in refusals if r["kind"] == "undeclared")
    if undeclared:
        assert type(refused) is Undeclared
        assert list(refused.names) == undeclared
        return
    assert isinstance(refused, (Mistyped, Conflict, NameCollision))
    assert type(refused) in {REFUSALS[r["kind"]] for r in refusals}
    named = {path(r["name"]) for r in refusals if REFUSALS[r["kind"]] is type(refused)}
    assert refused.at in named


def _rows(op: str) -> list:
    rows = [row for row in VECTORS if row["op"] == op]
    return [pytest.param(row, id=f"{op}-{i}") for i, row in enumerate(rows)]


def _over_all(row: dict[str, Any]) -> Callable[[], Config]:
    """The row's chain of `over`s, its configs decoded first, so a config the decoder refuses
    fails the test rather than standing in for the refusal under test."""
    base = _config(row["base"])
    changes = [(_config(update["change"]), update["layer"]) for update in row["updates"]]

    def chain() -> Config:
        config = base
        for change, layer in changes:
            config = over(config, change, layer=layer)
        return config

    return chain


def test_a_row_naming_one_path_twice_is_refused():
    with pytest.raises(RepeatedName):
        _config(
            [
                {"name": "a", "schema": "int"},
                {"name": "a", "schema": "int", "value": 1, "history": []},
            ]
        )


@pytest.mark.parametrize("row", _rows("both"))
def test_union_matches_the_model(row: dict[str, Any]):
    parts = [_config(part) for part in row["parts"]]
    _matches(row["outcome"], lambda: union(*parts))


@pytest.mark.parametrize("row", _rows("over"))
def test_over_matches_the_model(row: dict[str, Any]):
    _matches(row["outcome"], _over_all(row))


@pytest.mark.parametrize("row", _rows("within"))
def test_within_matches_the_model(row: dict[str, Any]):
    config = _config(row["config"])
    _matches(row["outcome"], lambda: within(row["prefix"], config))


@pytest.mark.parametrize("row", _rows("canonical"))
def test_the_digest_reads_the_models_canonical_form(row: dict[str, Any]):
    assert digest(_config(row["config"])) == content_digest(row["canonical"])


@pytest.mark.parametrize("row", _rows("record"))
def test_a_records_key_order_never_reaches_the_digest(row: dict[str, Any]):
    expected = content_digest([[["r"], dict(row["canonical"])]])
    assert {digest(given("r", dict(order))) for order in row["orders"]} == {expected}


def _value(spelled: Any) -> Any:
    """A row's value: an object with the one key `$secret` is a secret reference, and any other
    object a record in the row's own field order."""
    match spelled:
        case {"$secret": dict(ref)} if len(spelled) == 1:
            return SecretRef(**ref)
        case dict():
            return {key: _value(item) for key, item in spelled.items()}
        case list():
            return [_value(item) for item in spelled]
        case _:
            return spelled


def _hashed_as_written(canonical: Any) -> str:
    """The digest of `r` bound to a value whose canonical form the model wrote, hashed in the
    model's own key order rather than sorted again, so a model that ordered keys otherwise than
    Python's encoder would give another digest."""
    written = json.dumps([[["r"], canonical]], separators=(",", ":"))
    return hashlib.sha256(written.encode()).hexdigest()[:16]


@pytest.mark.parametrize("row", _rows("value"))
def test_a_value_reaches_the_digest_as_the_model_encodes_it(row: dict[str, Any]):
    expected = _hashed_as_written(row["canonical"])
    assert {digest(given("r", _value(order))) for order in row["orders"]} == {expected}


@pytest.mark.parametrize("row", _rows("join"))
def test_union_joins_the_values_the_model_encodes_alike(row: dict[str, Any]):
    left, right = (given("r", _value(row[side])) for side in ("left", "right"))
    if row["joins"]:
        assert union(left, right) == union(right, left) == left
        assert digest(left) == digest(right)
        return
    for parts in ((left, right), (right, left)):
        with pytest.raises(Conflict):
            union(*parts)
    assert digest(left) != digest(right)


def _attempt(compose) -> Any:
    try:
        return _held(compose())
    except CompositionRefused as refused:
        return type(refused)


@pytest.mark.parametrize("row", [r for r in _rows("both") if len(r.values[0]["parts"]) == 2])
def test_union_commutes_and_within_distributes(row: dict[str, Any]):
    a, b = map(_config, row["parts"])
    assert _attempt(lambda: union(a, b)) == _attempt(lambda: union(b, a))
    if "ok" in row["outcome"]:
        assert _held(within("n", union(a, b))) == _held(union(within("n", a), within("n", b)))


@pytest.mark.parametrize("row", [r for r in _rows("both") if len(r.values[0]["parts"]) == 3])
def test_union_groups_either_way_where_defined(row: dict[str, Any]):
    a, b, c = map(_config, row["parts"])
    flat = _attempt(lambda: union(a, b, c))
    groupings = (_attempt(lambda: union(union(a, b), c)), _attempt(lambda: union(a, union(b, c))))
    if isinstance(flat, tuple):
        assert groupings == (flat, flat)
    else:
        assert not any(isinstance(g, tuple) for g in groupings)


@pytest.mark.parametrize("row", _rows("over_family"))
def test_over_on_a_base_with_families_matches_the_model(row):
    base = _with_families(row["base"], row["families"])
    changes = [
        (_with_families(update["change"], update["families"]), update["layer"])
        for update in row["updates"]
    ]

    def chain() -> Config:
        config = base
        for change, layer in changes:
            config = over(config, change, layer=layer)
        return config

    _matches(row["outcome"], chain)
    if "ok" in row["outcome"]:
        assert chain().families == base.families
