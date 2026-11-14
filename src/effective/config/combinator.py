"""Configs composed top down: a base bound in code, then layers over it, each checked against what
the base declares. Pure: nothing here reads the environment, a file or the clock.

    firm = both(given("case", "sla-cap"), given("critic", True), given("erp", "scripted"))
    live = over(firm, given("erp", "live"), layer="live")
    resolve(live, Firm)                  # Firm(case='sla-cap', critic=True, erp='live')
    both(firm, given("critic", False))   # Conflict: critic is True in one part, False in another

| combinator | what it does | refuses with |
|---|---|---|
| `declare(name, schema)` | a hole a layer or the command line fills | `NameCollision` |
| `given(name, value, schema=None)` | a binding; the schema is inferred when omitted | `Mistyped` |
| `both(*parts)` | the union of compatible parts | `Conflict`, `Mistyped`, `NameCollision` |
| `over(base, change, layer=L)` | `change` over `base`, checked | `Undeclared`, `Mistyped` |
| `within(prefix, config)` | every name under `prefix` | `NameCollision` |
| `resolve(config, model)` | the values as a pydantic model | `UnboundName`, `Undeclared` |

Three notions are kept apart. `digest` is value identity: names and values only, what a run
admits. `==` is config equality: names, schemas and values, since `x = 1` under `INT` and under
`optional(INT)` accept different updates. `history` is provenance: the layers that set a name, in
order, outside both.

A name is a dotted path at the API (`"models.critic"`) and a tuple of segments inside, `Path`.
Refusals keep those paths and render dotted names in `__str__`. A record's keys are segments too,
so no record can take the shape the canonical form gives a `SecretRef`.

`spelled` and `unspelled` write a schema as JSON and read it back, and `as_json` and `from_json`
do the same for a value at its schema, for a request that is recorded or crosses a process
(`effective.config.pinned`).

A config holds its values frozen: lists as tuples, records as read-only mappings, `-0.0` as `0.0`.
Every read (`value`, `resolve`) hands out a thawed copy, so nothing a caller holds can change a
config, and equality, hashing and `Conflict` agree on one canonical form.
"""

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise
from types import MappingProxyType
from typing import Any, assert_never

from pydantic import BaseModel, ValidationError

from effective.config.secrets import SecretRef
from effective.handlers.base import content_digest
from effective.ops import CompositionRefused

type Value = bool | int | float | str | SecretRef | Sequence[Value] | Mapping[str, Value] | None
type Path = tuple[str, ...]

_SEGMENT = re.compile(r"[a-z](?:[a-z0-9]|_(?!_))*")
"""A name's segment. No segment holds `__`, so an environment variable's `A__B` reads back one
way."""


def path(name: str) -> Path:
    """The segments of a dotted name, refusing a name that is not one."""
    segments = tuple(name.split("."))
    if not all(_SEGMENT.fullmatch(segment) for segment in segments):
        raise NameCollision(segments)
    return segments


# --- schemas -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scalar:
    kind: str

    def admits(self, value: Any) -> bool:
        # `type(...) is` rather than `isinstance`: `True` is not an `int`, `1` is not a `float`.
        if type(value) is not {"bool": bool, "int": int, "float": float, "str": str}[self.kind]:
            return False
        return self.kind != "float" or math.isfinite(value)


@dataclass(frozen=True)
class Secret:
    def admits(self, value: Any) -> bool:
        return type(value) is SecretRef


@dataclass(frozen=True)
class Optional:
    inner: Schema

    def admits(self, value: Any) -> bool:
        return value is None or self.inner.admits(value)


@dataclass(frozen=True)
class ListOf:
    item: Schema

    def admits(self, value: Any) -> bool:
        return type(value) is list and all(self.item.admits(v) for v in value)


@dataclass(frozen=True)
class Record:
    fields: tuple[tuple[str, Schema], ...]

    def admits(self, value: Any) -> bool:
        if type(value) is not dict or set(value) != {name for name, _ in self.fields}:
            return False
        if not all(_SEGMENT.fullmatch(name) for name in value):
            return False
        return all(schema.admits(value[name]) for name, schema in self.fields)


type Schema = Scalar | Secret | Optional | ListOf | Record

BOOL, INT, FLOAT, STR = Scalar("bool"), Scalar("int"), Scalar("float"), Scalar("str")
SECRET = Secret()


def optional(inner: Schema) -> Schema:
    """`None` or a value of `inner`: the only schema that admits `None`."""
    return Optional(inner)


def list_of(item: Schema) -> Schema:
    """An ordered list whose every item `item` admits; the order is part of the value."""
    return ListOf(item)


def record(**fields: Schema) -> Schema:
    """An object with exactly these names, each a segment as a name's are."""
    for name in fields:
        path(name)
    return Record(tuple(sorted(fields.items())))


def _inferred(at: Path, value: Any) -> Schema:
    match value:
        case bool():
            return BOOL
        case int():
            return INT
        case float():
            return FLOAT
        case str():
            return STR
        case SecretRef():
            return SECRET
        case list() if value:
            item = _inferred(at, value[0])
            if not all(item.admits(v) for v in value):
                raise Mistyped(at, list_of(item), value)
            return list_of(item)
        case dict() if all(type(key) is str and _SEGMENT.fullmatch(key) for key in value):
            return record(**{key: _inferred((*at, key), v) for key, v in value.items()})
        case _:
            # `None` and `[]` say nothing of the schema they belong to, so they need one.
            raise Mistyped(at, None, value)


class Unspelled(ValueError):
    """JSON that `spelled` never writes."""

    def __init__(self, spelling: Any) -> None:
        super().__init__(spelling)
        self.spelling = spelling

    def __str__(self) -> str:
        return f"no schema is spelled {self.spelling!r}"


def spelled(schema: Schema) -> Any:
    """`schema` as JSON, for a request that crosses a process or is recorded: `"int"`,
    `{"optional": "float"}`, `{"list": "str"}`, `{"record": {"p": "int"}}`, `"secret"`."""
    match schema:
        case Scalar(kind=kind):
            return kind
        case Secret():
            return "secret"
        case Optional(inner=inner):
            return {"optional": spelled(inner)}
        case ListOf(item=item):
            return {"list": spelled(item)}
        case Record(fields=fields):
            return {"record": {name: spelled(field) for name, field in fields}}
        case unreachable:
            assert_never(unreachable)


def unspelled(spelling: Any) -> Schema:
    """The schema `spelled` wrote."""
    match spelling:
        case dict() if len(spelling) != 1:
            raise Unspelled(spelling)
        case "bool" | "int" | "float" | "str":
            return Scalar(spelling)
        case "secret":
            return SECRET
        case {"optional": inner}:
            return optional(unspelled(inner))
        case {"list": item}:
            return list_of(unspelled(item))
        case {"record": dict() as fields}:
            return record(**{name: unspelled(field) for name, field in fields.items()})
        case _:
            raise Unspelled(spelling)


def as_json(value: Value) -> Any:
    """A value in plain JSON: a `SecretRef` as its fields, which only a schema reads back."""
    match value:
        case SecretRef():
            return value.model_dump(mode="json")
        case list() | tuple():
            return [as_json(v) for v in value]
        case dict() | MappingProxyType():
            return {key: as_json(v) for key, v in value.items()}
        case _:
            return value


def from_json(at: Path, schema: Schema, raw: Any) -> Value:
    """The value `raw` stands for at `schema`, the inverse of `as_json`; `Mistyped` when `schema`
    refuses it."""
    match schema, raw:
        case Secret(), dict():
            try:
                value: Value = SecretRef.model_validate(raw)
            except ValidationError:
                raise Mistyped(at, schema, raw) from None
        case Optional(inner=inner), _ if raw is not None:
            value = from_json(at, inner, raw)
        case ListOf(item=item), list():
            value = [from_json(at, item, v) for v in raw]
        case Record(fields=fields), dict() if set(raw) == {name for name, _ in fields}:
            value = {name: from_json((*at, name), field, raw[name]) for name, field in fields}
        case _:
            value = raw
    if not schema.admits(value):
        raise Mistyped(at, schema, raw)
    return value


# --- refusals ------------------------------------------------------------------------------------


class Conflict(CompositionRefused):
    """Two parts of a `both` bind one name to different values."""

    def __init__(self, at: Path, left: Value, right: Value) -> None:
        super().__init__(at, left, right)
        self.at, self.left, self.right = at, left, right

    def __str__(self) -> str:
        return f"{'.'.join(self.at)} is {self.left!r} in one part and {self.right!r} in another"


class Mistyped(CompositionRefused):
    """A value outside its name's schema, or two parts declaring one name at two schemas. With no
    schema, the value (`None`, `[]`) needs one stated."""

    def __init__(self, at: Path, schema: Schema | None, found: Any) -> None:
        super().__init__(at, schema, found)
        self.at, self.schema, self.found = at, schema, found

    def __str__(self) -> str:
        if self.schema is None:
            return f"{'.'.join(self.at)} needs an explicit schema for {self.found!r}"
        return f"{'.'.join(self.at)} needs a value of {self.schema!r}, not {self.found!r}"


class Undeclared(CompositionRefused):
    """Names a layer sets, or a model leaves out, that the config does not declare."""

    def __init__(self, names: Sequence[Path], layer: str | None) -> None:
        super().__init__(names, layer)
        self.names, self.layer = tuple(sorted(names)), layer

    def __str__(self) -> str:
        where = "" if self.layer is None else f" by the layer {self.layer!r}"
        return f"undeclared {', '.join('.'.join(at) for at in self.names)}{where}"


class UnboundName(CompositionRefused):
    """Declared names with no value when the config is resolved."""

    def __init__(self, names: Sequence[Path]) -> None:
        super().__init__(names)
        self.names = tuple(sorted(names))

    def __str__(self) -> str:
        return f"unbound {', '.join('.'.join(at) for at in self.names)}"


class NameCollision(CompositionRefused):
    """A name both declared and the prefix of another, or a name that is no dotted path."""

    def __init__(self, at: Path, declared: Path | None = None) -> None:
        super().__init__(at, declared)
        self.at, self.declared = at, declared

    def __str__(self) -> str:
        if self.declared is None:
            return f"{'.'.join(self.at)} is not a dotted path of lower-case segments"
        return f"{'.'.join(self.declared)} is declared, so {'.'.join(self.at)} cannot be"


# --- the config ----------------------------------------------------------------------------------


def _frozen(value: Any) -> Any:
    """`value` as a config holds it: lists as tuples, records as read-only mappings, `-0.0` as
    `0.0`, so a held value cannot change and has one canonical form."""
    match value:
        case list() | tuple():
            return tuple(_frozen(v) for v in value)
        case dict() | MappingProxyType():
            return MappingProxyType({key: _frozen(v) for key, v in value.items()})
        case float() if value == 0.0:
            return 0.0
        case _:
            return value


def _thawed(value: Any) -> Any:
    """A fresh, mutable copy of a held value: what every read hands out."""
    match value:
        case tuple():
            return [_thawed(v) for v in value]
        case MappingProxyType():
            return {key: _thawed(v) for key, v in value.items()}
        case _:
            return value


def _tagged(value: Value) -> Any:
    """The canonical form of a value: records' keys sorted (by the JSON encoding), lists in order,
    a secret reference tagged so it never reads as a record."""
    match value:
        case SecretRef():
            return {"$secret": value.model_dump(mode="json")}
        case list() | tuple():
            return [_tagged(v) for v in value]
        case dict() | MappingProxyType():
            return {key: _tagged(v) for key, v in value.items()}
        case _:
            return value


def _encoded(value: Value) -> str:
    return json.dumps(_tagged(value), sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, eq=False)
class Config:
    """Declared names with their schemas, the values bound to some of them, and each bound name's
    history of layers. Build one with `declare`, `given`, `both`, `over` and `within`; read it
    with `value`, `names`, `history`, `digest` and `resolve`."""

    schemas: Mapping[Path, Schema]
    values: Mapping[Path, Value]
    histories: Mapping[Path, tuple[str, ...]]

    def __post_init__(self) -> None:
        held = {at: _frozen(value) for at, value in self.values.items()}
        object.__setattr__(self, "schemas", MappingProxyType(dict(self.schemas)))
        object.__setattr__(self, "values", MappingProxyType(held))
        object.__setattr__(self, "histories", MappingProxyType(dict(self.histories)))
        for name, after in pairwise(sorted(self.schemas)):
            if after[: len(name)] == name:
                raise NameCollision(after, name)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Config):
            return NotImplemented
        return dict(self.schemas) == dict(other.schemas) and _canonical(self) == _canonical(other)

    def __hash__(self) -> int:
        return hash(content_digest(_canonical(self)))

    def value(self, name: str) -> Value:
        """A copy of the value bound to `name`."""
        return _thawed(self.values[path(name)])

    def names(self) -> tuple[Path, ...]:
        """Every declared name, sorted, bound or not."""
        return tuple(sorted(self.schemas))


def _canonical(config: Config) -> list[Any]:
    return [[list(at), _tagged(config.values[at])] for at in sorted(config.values)]


empty = Config({}, {}, {})
"""The config with nothing declared: `both`'s identity, and `over`'s on the right."""


def declare(name: str, schema: Schema) -> Config:
    """A hole: `name` declared at `schema`, for a layer or the command line to fill."""
    return Config({path(name): schema}, {}, {})


def given(name: str, value: Value, schema: Schema | None = None) -> Config:
    """`name` bound to a copy of `value`, declared at `schema` or at the schema `value` implies.
    `None` and `[]` imply none, so they need `schema`: a budget a layer may set later is
    `given("budget", None, optional(FLOAT))`."""
    at = path(name)
    found = _inferred(at, value) if schema is None else schema
    if not found.admits(value):
        raise Mistyped(at, found, value)
    return Config({at: found}, {at: value}, {at: ()})


def both(*parts: Config) -> Config:
    """The union of `parts`. A name declared in two parts must have one schema there, and a name
    bound in two parts one value; its history is the parts' histories merged, kept as is when
    they agree and sorted otherwise, so `both` stays commutative and idempotent."""
    schemas: dict[Path, Schema] = {}
    values: dict[Path, Value] = {}
    histories: dict[Path, tuple[str, ...]] = {}
    for part in parts:
        for at, schema in part.schemas.items():
            if schemas.setdefault(at, schema) != schema:
                raise Mistyped(at, schemas[at], schema)
        for at, value in part.values.items():
            if at in values and _encoded(values[at]) != _encoded(value):
                raise Conflict(at, values[at], value)
            values[at] = value
            held, new = histories.get(at), part.histories[at]
            histories[at] = new if held in (None, new) else tuple(sorted({*held, *new}))
    return Config(schemas, values, histories)


def over(base: Config, change: Config, *, layer: str) -> Config:
    """`change`'s values over `base`'s, each name checked against `base`'s declarations before
    anything merges: a name `change` declares or binds that `base` lacks is `Undeclared`, a value
    `base`'s schema refuses `Mistyped`. The declarations stay `base`'s, so a layer never narrows
    or widens a schema, and each name `change` binds records `layer` in its history."""
    if missing := set(change.schemas) - set(base.schemas):
        raise Undeclared(tuple(missing), layer)
    for at, value in change.values.items():
        if not base.schemas[at].admits(_thawed(value)):
            raise Mistyped(at, base.schemas[at], value)
    histories = dict(base.histories)
    for at in change.values:
        histories[at] = (*base.histories.get(at, ()), layer)
    return Config(base.schemas, {**base.values, **change.values}, histories)


def within(prefix: str, config: Config) -> Config:
    """`config` with every name under `prefix`, a segment or a dotted path:
    `within("horizon", given("seed", 7))` binds `horizon.seed`."""
    head = path(prefix)

    def under[T](mapping: Mapping[Path, T]) -> dict[Path, T]:
        return {(*head, *at): item for at, item in mapping.items()}

    return Config(under(config.schemas), under(config.values), under(config.histories))


def digest(config: Config) -> str:
    """Value identity: the bound names and their values, in canonical form. The same values
    reached through other layers or other schemas have the same digest."""
    return content_digest(_canonical(config))


def history(config: Config, name: str) -> tuple[str, ...]:
    """The layers that set `name`, in order; empty for a value bound by `given` and never
    updated."""
    return config.histories.get(path(name), ())


def resolve[M: BaseModel](config: Config, model: type[M]) -> M:
    """The config's values as `model`, a dotted name becoming a nested object. A declared name
    with no value is `UnboundName`; a top-level name `model` has no field for, or a required field
    the config lacks, is `Undeclared`. Below the top level the model's own validation decides, so
    a nested model that must refuse extra names says `extra="forbid"`."""
    if unbound := set(config.schemas) - set(config.values):
        raise UnboundName(tuple(unbound))
    data: dict[str, Any] = {}
    for at in sorted(config.values):
        node = data
        for segment in at[:-1]:
            node = node.setdefault(segment, {})
        node[at[-1]] = _thawed(config.values[at])
    fields = model.model_fields
    required = {name for name, field in fields.items() if field.is_required()}
    if undeclared := (set(data) - set(fields)) | (required - set(data)):
        raise Undeclared(tuple((name,) for name in undeclared), None)
    return model.model_validate(data)
