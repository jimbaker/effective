"""Configs composed top down: a base bound in code, then layers over it, each checked against what
the base declares. Pure: nothing here reads the environment, a file or the clock.

    firm = union(given("case", "sla-cap"), given("critic", True), given("erp", "scripted"))
    live = over(firm, given("erp", "live"), layer="live")
    resolve(live, Firm)                  # Firm(case='sla-cap', critic=True, erp='live')
    union(firm, given("critic", False))  # Conflict: critic is True in one part, False in another

A caller reads these through the package, `from effective import config as cfg`, as `cfg.union`,
`cfg.over` and the rest.

| combinator                        | what it does              | refuses with             |
|-----------------------------------|---------------------------|--------------------------|
| `declare(name, schema)`           | a hole a layer or the     | `NameCollision`          |
|                                   | command line fills        |                          |
| `given(name, value, schema=None)` | a binding; the schema is  | `Mistyped`               |
|                                   | inferred when omitted     |                          |
| `union(*parts)`                   | the union of compatible   | `Conflict`, `Mistyped`,  |
|                                   | parts                     | `NameCollision`          |
| `over(base, change, layer=L)`     | `change` over `base`,     | `Undeclared`, `Mistyped` |
|                                   | checked                   |                          |
| `within(prefix, config)`          | every name under `prefix` | `NameCollision`          |
| `resolve(config, model)`          | the values as a model     | `UnboundName`,           |
|                                   |                           | `Undeclared`, `Reshaped` |

Three notions are kept apart. `digest` is value identity: names and values only, what a run
admits. `==` is config equality: names, schemas and values, since `x = 1` under `INT` and under
`optional(INT)` accept different updates. `history` is provenance, kept out of `==` and the
digest: which layers set a name. It keeps no earlier value, and its order is the order of
application only along one chain of `over`s (see `history`).

A name declared at `map_of(...)` is a family: each key of its map is a name of its own, one
segment below it, so a layer sets the keys it names and keeps the rest, and `history` records the
layer that set each (`formal/lean/Effective/ConfigFamily.lean`). A `one_of` is a record whose tag
names its shape, set whole, as every other value is.

A name is a dotted path at the API (`"models.critic"`) and a tuple of segments inside, `Path`.
Refusals keep those paths and render dotted names in `__str__`. A record's keys are segments too,
so no record can take the shape the canonical form gives a `SecretRef`.

`spelled` and `unspelled` write a schema as JSON and read it back, and `as_json` and `from_json`
do the same for a value at its schema, for a request that is recorded or crosses a process
(`effective.config.pinned`).

A config holds its values frozen: lists as tuples, records as read-only mappings, `-0.0` as `0.0`,
and text as JSON reads it back, two surrogates joined into the character they encode.
Every read (`value`, `resolve`) hands out a thawed copy, so nothing a caller holds can change a
config, and equality, hashing and `Conflict` agree on one canonical form.
"""

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType, NoneType, UnionType
from typing import (
    Annotated,
    Any,
    Literal,
    TypeAliasType,
    Union,
    assert_never,
    get_args,
    get_origin,
)

from pydantic import BaseModel, RootModel, ValidationError

from effective.config.secrets import SecretRef
from effective.digest import content_digest
from effective.refusals import CompositionRefused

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


@dataclass(frozen=True)
class MapOf:
    value: Schema

    def admits(self, value: Any) -> bool:
        if type(value) is not dict:
            return False
        if not all(type(key) is str and _SEGMENT.fullmatch(key) for key in value):
            return False
        return all(self.value.admits(v) for v in value.values())


@dataclass(frozen=True)
class OneOf:
    tag: str
    cases: tuple[tuple[str, Record], ...]

    def admits(self, value: Any) -> bool:
        if type(value) is not dict or type(chosen := value.get(self.tag)) is not str:
            return False
        if (case := dict(self.cases).get(chosen)) is None:
            return False
        return case.admits({key: v for key, v in value.items() if key != self.tag})


type Schema = Scalar | Secret | Optional | ListOf | Record | MapOf | OneOf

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


def map_of(value: Schema) -> Schema:
    """A map from segments, as a name's are, to values `value` admits. Declared as a name's
    schema, it makes the name a family: each key is a name of its own, declared at `value` when
    first bound, so a layer sets the keys it names and keeps the rest. Inside another schema, the
    map is one value, set whole."""
    return MapOf(value)


def one_of(tag: str, cases: Mapping[str, Schema]) -> Schema:
    """A record whose `tag` field names one of `cases`, each a record without that field, whose
    shape the rest of the value takes: `one_of("kind", {"dotenv": record(at=STR)})` admits
    `{"kind": "dotenv", "at": ".env"}`. A case is any nonempty text, since a tag often names
    something outside this module (`gcp-secret-manager`)."""
    path(tag)
    records: list[tuple[str, Record]] = []
    for case, schema in cases.items():
        if not (type(case) is str and case and isinstance(schema, Record)):
            raise Malformed((tag,), "no schema")
        if type(schema) is not Record or tag in {name for name, _ in schema.fields}:
            raise NameCollision((tag,))
        records.append((case, schema))
    return OneOf(tag, tuple(sorted(records)))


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
    `{"optional": "float"}`, `{"list": "str"}`, `{"record": {"p": "int"}}`, `"secret"`,
    `{"map": "str"}`, `{"one_of": {"tag": "kind", "cases": {"a": {"record": {}}}}}`."""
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
        case MapOf(value=value):
            return {"map": spelled(value)}
        case OneOf(tag=tag, cases=cases):
            return {"one_of": {"tag": tag, "cases": {name: spelled(c) for name, c in cases}}}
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
        case {"map": value}:
            return map_of(unspelled(value))
        case {"one_of": {"tag": str() as tag, "cases": dict() as cases}} if (
            len(spelling["one_of"]) == 2
        ):
            try:
                return one_of(tag, {name: unspelled(c) for name, c in cases.items()})
            except Malformed, NameCollision:
                raise Unspelled(spelling) from None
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
    refuses it. A whole number at a float schema reads as that float, since JSON, YAML, and a
    command line write `40` for a threshold; a boolean stays refused there."""
    match schema, raw:
        case Scalar(kind="float"), int() if not isinstance(raw, bool):
            try:
                value = float(raw)
            except OverflowError:
                raise Mistyped(at, schema, raw) from None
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
        case MapOf() | OneOf(), dict():
            value = _keyed(at, schema, raw)
        case _:
            value = raw
    if not schema.admits(value):
        raise Mistyped(at, schema, raw)
    return value


def _keyed(at: Path, schema: MapOf | OneOf, raw: dict[str, Any]) -> Value:
    """A map's value from JSON, each key at the map's value schema; or a one_of's, the fields
    besides its tag at the record its tag names. A tag that is no string or names no case is left
    as it is, for the schema to refuse."""
    match schema:
        case MapOf(value=item):
            return {key: from_json((*at, key), item, v) for key, v in raw.items()}
        case OneOf(tag=tag, cases=cases) if (
            type(chosen := raw.get(tag)) is str and (case := dict(cases).get(chosen)) is not None
        ):
            fields = from_json(at, case, {key: v for key, v in raw.items() if key != tag})
            return {tag: raw[tag], **fields} if isinstance(fields, dict) else raw
        case OneOf():
            return raw
        case unreachable:
            assert_never(unreachable)


# --- refusals ------------------------------------------------------------------------------------


class Conflict(CompositionRefused):
    """Two parts of a `union` bind one name to different values."""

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


class Reshaped(CompositionRefused):
    """Names the resolved model holds at values other than the config's, or holds with no value
    in the config, or drops."""

    def __init__(self, names: Sequence[Path]) -> None:
        super().__init__(names)
        self.names = tuple(sorted(names))

    def __str__(self) -> str:
        named = ", ".join(".".join(at) or "<root>" for at in self.names)
        return f"reshaped by the model: {named}"


class NameCollision(CompositionRefused):
    """A name both declared and the prefix of another, or a name that is no dotted path."""

    def __init__(self, at: Path, declared: Path | None = None) -> None:
        super().__init__(at, declared)
        self.at, self.declared = at, declared

    def __str__(self) -> str:
        if self.declared is None:
            return f"{'.'.join(map(str, self.at))} is not a dotted path of lower-case segments"
        return f"{'.'.join(self.declared)} is declared, so {'.'.join(self.at)} cannot be"


class Malformed(CompositionRefused):
    """A config built by hand that the combinators could not have built: an invalid schema, a
    value with no history, or a history with no value."""

    def __init__(
        self,
        at: Path,
        reason: Literal["no schema", "no history", "no value"],
    ) -> None:
        super().__init__(at, reason)
        self.at, self.reason = at, reason

    def __str__(self) -> str:
        return f"{'.'.join(self.at)} has {self.reason}"


def _is_schema(candidate: Any) -> bool:
    """Whether `candidate` is a schema of this module's closed language, exactly: a subclass could
    admit more than its kind, so that values its schema should tell apart compare equal."""
    if type(candidate) not in (Scalar, Secret, Optional, ListOf, Record, MapOf, OneOf):
        return False
    schema: Schema = candidate
    match schema:
        case Scalar(kind=kind):
            return type(kind) is str and kind in ("bool", "int", "float", "str")
        case Secret():
            return True
        case Optional(inner=inner):
            return _is_schema(inner)
        case ListOf(item=item):
            return _is_schema(item)
        case Record(fields=fields):
            return _is_fields(fields)
        case MapOf(value=value):
            return _is_schema(value)
        case OneOf(tag=tag, cases=cases):
            return _is_cases(tag, cases)
        case unreachable:
            assert_never(unreachable)


def _is_cases(tag: Any, cases: Any) -> bool:
    """A one_of's tag and cases as `one_of` builds them: a segment, and a tuple of `(case,
    record)` pairs sorted by case, each case nonempty text held once, no record naming the tag."""
    if type(tag) is not str or not _SEGMENT.fullmatch(tag) or type(cases) is not tuple:
        return False
    if not all(type(pair) is tuple and len(pair) == 2 for pair in cases):
        return False
    names = [name for name, _ in cases]
    if not all(type(name) is str and name for name in names) or names != sorted(set(names)):
        return False
    return all(
        type(case) is Record and _is_schema(case) and tag not in {n for n, _ in case.fields}
        for _, case in cases
    )


def _is_fields(fields: Any) -> bool:
    """A record's fields as `record` builds them: a tuple of `(name, schema)` pairs, sorted by
    name, each name a segment held once."""
    if type(fields) is not tuple:
        return False
    if not all(type(pair) is tuple and len(pair) == 2 for pair in fields):
        return False
    names = [name for name, _ in fields]
    if not all(type(name) is str and _SEGMENT.fullmatch(name) for name in names):
        return False
    return names == sorted(set(names)) and all(_is_schema(field) for _, field in fields)


def _is_layers(history: Any) -> bool:
    return type(history) is tuple and all(type(layer) is str for layer in history)


# --- the config ----------------------------------------------------------------------------------


def _read_back(text: str) -> str:
    """`text` as JSON reads it back, with two surrogates joined into the character they encode, so
    a value read from a record is the value held when it was written."""
    return text if text.isascii() else json.loads(json.dumps(text))


def _frozen(value: Any) -> Any:
    """`value` as a config holds it: lists as tuples, records as read-only mappings, `-0.0` as
    `0.0`, text as JSON reads it back, so a held value cannot change and has one canonical form."""
    match value:
        case str() if type(value) is str:  # a subclass is refused as it stands
            return _read_back(value)
        case SecretRef(scope=scope, name=name, purpose=purpose) if type(value) is SecretRef:
            return SecretRef(
                scope=_read_back(scope), name=_read_back(name), purpose=_read_back(purpose)
            )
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
    history of layers, and the families: each name declared at `map_of(...)`, with the schema of
    its members. A family's members are the names one segment below it, each declared at that
    schema when it is first bound, so a layer sets the keys it names and keeps the rest. Build one
    with `declare`, `given`, `union`, `over` and `within`; read it with `value`, `names`,
    `history`, `digest` and `resolve`.

    Built by hand, it is checked to hold what those combinators would build: every name a dotted
    path declared at a schema, no name the prefix of another except a family of its members,
    every bound name with a history of layers and a value its schema admits, and no history
    without a value. A schema is one of this module's classes exactly,
    built as `record`, `optional` and `list_of` build it. That is the shape of the Lean model's
    `Entry` (`formal/lean/Effective/Config.lean`), which its laws assume, beside the table of
    families in `formal/lean/Effective/ConfigFamily.lean`."""

    schemas: Mapping[Path, Schema]
    values: Mapping[Path, Value]
    histories: Mapping[Path, tuple[str, ...]]
    families: Mapping[Path, Schema] = field(default_factory=dict)

    def __post_init__(self) -> None:
        held = {at: _frozen(value) for at, value in self.values.items()}
        object.__setattr__(self, "schemas", MappingProxyType(dict(self.schemas)))
        object.__setattr__(self, "values", MappingProxyType(held))
        object.__setattr__(self, "histories", MappingProxyType(dict(self.histories)))
        object.__setattr__(self, "families", MappingProxyType(dict(self.families)))
        _check_shape(self)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Config):
            return NotImplemented
        return (
            dict(self.schemas) == dict(other.schemas)
            and dict(self.families) == dict(other.families)
            and _canonical(self) == _canonical(other)
        )

    def __hash__(self) -> int:
        return hash(content_digest(_canonical(self)))

    def value(self, name: str) -> Value:
        """A copy of the value bound to `name`."""
        return _thawed(self.values[path(name)])

    def names(self) -> tuple[Path, ...]:
        """Every declared name, sorted, bound or not, the families among them."""
        return tuple(sorted(self.schemas.keys() | self.families.keys()))


def declarations(config: Config) -> dict[Path, Schema]:
    """Every name `config` declares, at its schema; a family at `map_of` of its members' schema,
    as a flag or a variable that sets the family whole reads it."""
    return {**config.schemas, **{at: MapOf(item) for at, item in config.families.items()}}


def _check_shape(config: Config) -> None:
    """Refuse a config the combinators could not have built (see `Config`)."""
    _check_declared(config.schemas, config.families)
    if undeclared := set(config.values) - set(config.schemas):
        raise Undeclared(tuple(undeclared), None)
    for at, value in config.values.items():
        if not _is_layers(config.histories.get(at)):
            raise Malformed(at, "no history")
        if not config.schemas[at].admits(_thawed(value)):
            raise Mistyped(at, config.schemas[at], _thawed(value))
    if unbound := set(config.histories) - set(config.values):
        raise Malformed(min(unbound), "no value")


def _check_declared(schemas: Mapping[Path, Schema], families: Mapping[Path, Schema]) -> None:
    """Every declared name a dotted path at a schema, and none the prefix of another, except that
    a family prefixes its members: names one segment below it, declared at its members' schema."""
    for at, schema in (*schemas.items(), *families.items()):
        if (
            type(at) is not tuple
            or not at
            or not all(type(seg) is str and _SEGMENT.fullmatch(seg) for seg in at)
        ):
            raise NameCollision(at)
        if not _is_schema(schema):
            raise Malformed(at, "no schema")
    if both := schemas.keys() & families.keys():
        raise NameCollision(min(both))
    names = schemas.keys() | families.keys()
    for at in names:
        for above in (at[:end] for end in range(1, len(at)) if at[:end] in names):
            if above not in families or len(at) != len(above) + 1 or at not in schemas:
                raise NameCollision(at, above)
            if schemas[at] != families[above]:
                raise Mistyped(at, families[above], schemas[at])


def declared_at(config: Config, at: Path) -> Schema | None:
    """The schema `at` is declared at, or would be as a new member of a family; `None` when it is
    neither declared nor a family's member."""
    if (schema := declarations(config).get(at)) is not None:
        return schema
    return config.families.get(at[:-1])


def _canonical(config: Config) -> list[Any]:
    """The values `resolve` gives, by name: each bound value, and `{}` for each family no value
    is bound under, so a family with no members has the digest of the empty map it resolves to."""
    held = {at[:-1] for at in config.values}
    empty = {at: {} for at in config.families if at not in held}
    rows = {**{at: _tagged(value) for at, value in config.values.items()}, **empty}
    return [[list(at), rows[at]] for at in sorted(rows)]


empty = Config({}, {}, {})
"""The config with nothing declared: `union`'s identity, and `over`'s on the right."""


def declare(name: str, schema: Schema) -> Config:
    """A hole: `name` declared at `schema`, for a layer or the command line to fill. At
    `map_of(...)`, `name` is a family with no members yet."""
    # lint: totality(selection): a map declares a family; every other schema declares one name.
    match schema:
        case MapOf(value=item):
            return Config({}, {}, {}, {path(name): item})
        case _:
            return Config({path(name): schema}, {}, {})


def bindings(config: Config) -> dict[str, Any]:
    """`config`'s bound values by dotted name, as JSON, in name order: the shape a recorded config
    is written in."""
    return {".".join(at): as_json(value) for at, value in sorted(config.values.items())}


def given(name: str, value: Value, schema: Schema | None = None) -> Config:
    """`name` bound to a copy of `value`, declared at `schema` or at the schema `value` implies.
    `None` and `[]` imply none, so they need `schema`: a budget a layer may set later is
    `given("budget", None, optional(FLOAT))`. At `map_of(...)`, `name` is a family, and each of
    the map's keys is bound as a member of its own."""
    at = path(name)
    found = _inferred(at, value) if schema is None else schema
    if not found.admits(value):
        raise Mistyped(at, found, value)
    match found, value:
        case MapOf(value=item), Mapping():
            members: dict[Path, Value] = {(*at, str(key)): v for key, v in value.items()}
            schemas: dict[Path, Schema] = dict.fromkeys(members, item)
            return Config(schemas, members, dict.fromkeys(members, ()), {at: item})
        case _:
            return Config({at: found}, {at: value}, {at: ()})


def binding(base: Config, name: str, value: Value) -> Config:
    """`value` bound to `name` as `base` declares it: a family's map as its members, and any other
    name as one value at its schema, a map among them; a name `base` does not declare, at the
    schema `value` implies, for `over` to refuse."""
    at = path(name)
    if at in base.families:
        return given(name, value, MapOf(base.families[at]))
    if (schema := declared_at(base, at)) is None:
        return given(name, value)
    if not schema.admits(value):
        raise Mistyped(at, schema, value)
    return Config({at: schema}, {at: value}, {at: ()})


def union(*parts: Config) -> Config:
    """The union of `parts`. A name declared in two parts must have one schema there, and a name
    bound in two parts one value. Its history is the parts' histories merged, so that `union`
    stays commutative, associative and idempotent:

    | the two histories                  | the merged history         |
    |------------------------------------|----------------------------|
    | one empty, as a plain `given`'s    | the other                  |
    | equal                              | that history               |
    | nonempty and different             | their layers' sorted union |
    """
    schemas: dict[Path, Schema] = {}
    values: dict[Path, Value] = {}
    histories: dict[Path, tuple[str, ...]] = {}
    families: dict[Path, Schema] = {}
    for part in parts:
        for held, declared in ((schemas, part.schemas), (families, part.families)):
            for at, schema in declared.items():
                if held.setdefault(at, schema) != schema:
                    raise Mistyped(at, held[at], schema)
        for at, value in part.values.items():
            if at in values and _encoded(values[at]) != _encoded(value):
                raise Conflict(at, values[at], value)
            values[at] = value
            histories[at] = _merged(histories.get(at, ()), part.histories[at])
    return Config(schemas, values, histories, families)


def _merged(held: tuple[str, ...], new: tuple[str, ...]) -> tuple[str, ...]:
    if not held or held == new:
        return new
    if not new:
        return held
    return tuple(sorted({*held, *new}))


def over(base: Config, change: Config, *, layer: str) -> Config:
    """`change`'s values over `base`'s, each name checked against `base`'s declarations before
    anything merges: a name `change` declares or binds that `base` lacks is `Undeclared`, a value
    `base`'s schema refuses `Mistyped`. The declarations stay `base`'s, so a layer never narrows
    or widens a schema, and each name `change` binds records `layer` in its history. A member of
    one of `base`'s families that `change` binds is first declared in `base`, at the family's
    members' schema, so a layer sets the keys it names and keeps the rest."""
    members = {
        at: schema
        for at, schema in change.schemas.items()
        if at not in base.schemas and base.families.get(at[:-1]) == schema
    }
    declared = {*base.schemas, *members}
    if missing := (set(change.schemas) - declared) | (
        {at for at, item in change.families.items() if base.families.get(at) != item}
    ):
        raise Undeclared(tuple(missing), layer)
    if members:
        base = Config({**base.schemas, **members}, base.values, base.histories, base.families)
    for at, value in change.values.items():
        if not base.schemas[at].admits(_thawed(value)):
            raise Mistyped(at, base.schemas[at], value)
    histories = dict(base.histories)
    for at in change.values:
        histories[at] = (*base.histories.get(at, ()), layer)
    return Config(base.schemas, {**base.values, **change.values}, histories, base.families)


def over_bindings(base: Config, found: Mapping[str, Any], *, layer: str) -> Config:
    """`base` with `found`, JSON values by dotted name as `bindings` writes them, as the layer
    `layer`: each read at the name's schema, a name the base does not declare `Undeclared`."""
    names = {name: path(name) for name in found}
    schemas = {at: declared_at(base, at) for at in names.values()}
    if undeclared := [at for at, schema in schemas.items() if schema is None]:
        raise Undeclared(undeclared, layer)
    return over(
        base,
        union(
            *(
                binding(base, name, from_json(at, schema, found[name]))
                for name, at in sorted(names.items())
                if (schema := schemas[at]) is not None
            )
        ),
        layer=layer,
    )


def within(prefix: str, config: Config) -> Config:
    """`config` with every name under `prefix`, a segment or a dotted path:
    `within("horizon", given("seed", 7))` binds `horizon.seed`."""
    head = path(prefix)

    def under[T](mapping: Mapping[Path, T]) -> dict[Path, T]:
        return {(*head, *at): item for at, item in mapping.items()}

    return Config(
        under(config.schemas),
        under(config.values),
        under(config.histories),
        under(config.families),
    )


def digest(config: Config) -> str:
    """Value identity: the bound names and their values, in canonical form. The same values
    reached through other layers or other schemas have the same digest."""
    return content_digest(_canonical(config))


def history(config: Config, name: str) -> tuple[str, ...]:
    """The layers that set `name`; empty for a value bound by `given` and never updated.

    Along one chain of `over`s they are in the order applied, and a `union` with a plain `given`
    of the same value keeps that chain: `x` set by `z`, then `a`, has `("z", "a")` either way. A
    `union` of parts whose nonempty histories differ holds their layers sorted, since `union` must
    not depend on the order of its parts: the merged layers say which set the name, and not which
    applied last. An `over` after the merge appends its layer at the end, and an `over` keeps the
    base's history, not the change's."""
    return config.histories.get(path(name), ())


def of(model: type[BaseModel]) -> Config:
    """The config `model`'s fields declare, so a model is the one declaration of a command's
    options: each field named as the model names it, bound to its default when it has one and
    declared when it has none, at the schema its type gives. `resolve` reads the model back
    holding its own defaults. The fields are those Pydantic settled on, so inheritance is the
    model's, and `of` adds no law of its own.

    A type gives a schema when it is `str`, `int`, `float`, or `bool`; a `Literal` of strings,
    which is text, its choices left to the model to check; a list of one of those; one of
    those or `None`; or one of those through `Annotated` or a `type` alias. Any other type is
    `Mistyped`, naming the field: a command that takes a mapping, a nested model, or a choice of
    types gives its config by hand."""
    parts = []
    for name, held in model.model_fields.items():
        schema = _schema_of((name,), held.annotation)
        if held.is_required():
            parts.append(declare(name, schema))
        else:
            parts.append(given(name, held.get_default(call_default_factory=True), schema))
    return union(*parts)


_SCALAR_TYPES: Mapping[Any, Schema] = MappingProxyType(
    {str: STR, int: INT, float: FLOAT, bool: BOOL}
)


def _schema_of(at: Path, annotation: Any) -> Schema:
    """The schema of a field at `at` typed `annotation`, as `of` reads it."""
    origin, args = get_origin(annotation), get_args(annotation)
    if isinstance(annotation, TypeAliasType):
        return _schema_of(at, annotation.__value__)
    if origin is Annotated:
        return _schema_of(at, args[0])
    if origin in (Union, UnionType):
        match [arg for arg in args if arg is not NoneType]:
            case [one]:
                return optional(_schema_of(at, one))
    elif origin is Literal and all(type(arg) is str for arg in args):
        return STR
    elif origin is list and len(args) == 1:
        item = _schema_of(at, args[0])
        if isinstance(item, Scalar):
            return list_of(item)
    elif annotation in _SCALAR_TYPES:
        return _SCALAR_TYPES[annotation]
    raise Mistyped(at, None, annotation)


def resolve[M: BaseModel](config: Config, model: type[M]) -> M:
    """The config's values as `model`, a dotted name becoming a nested object, so that the run
    receives exactly the values `digest` names; a family reads as the map of its members, empty
    when it has none. A declared name with no value, other than a family, is `UnboundName`;
    a top-level name `model` has no field for, or a required field the config lacks, is
    `Undeclared`. The model validates strictly, so `given("x", 1)` into a `bool` field raises
    pydantic's `ValidationError`. A model that then holds other values than the config is
    `Reshaped`: the config's values are read before validation, the model's from its attributes
    and extras, past any serializer, and the two are compared as the digest spells them. So a
    default the config does not bind, a validator's change, an `int` made a `float`, a record
    made a `SecretRef`, a name a nested model drops, and a value of a type no config holds are
    each refused."""
    if unbound := set(config.schemas) - set(config.values):
        raise UnboundName(tuple(unbound))
    data: dict[str, Any] = {}
    for at in sorted(config.families):
        node = data
        for segment in at[:-1]:
            node = node.setdefault(segment, {})
        node.setdefault(at[-1], {})
    for at in sorted(config.values):
        node = data
        for segment in at[:-1]:
            node = node.setdefault(segment, {})
        node[at[-1]] = _thawed(config.values[at])
    fields = model.model_fields
    required = {name for name, field in fields.items() if field.is_required()}
    if undeclared := (set(data) - set(fields)) | (required - set(data)):
        raise Undeclared(tuple((name,) for name in undeclared), None)
    bound = _leaves(data)
    resolved = model.model_validate(data, strict=True)
    held = _leaves(_held(resolved))
    if reshaped := {at for at in bound.keys() | held.keys() if bound.get(at) != held.get(at)}:
        raise Reshaped(tuple(reshaped))
    return resolved


_FOREIGN = object()
"""What `_held` reads in place of a value no config can hold: it matches no bound value."""


def _held(value: Any) -> Any:
    """What a resolved model holds, read from its attributes, past any serializer: a nested
    model as a record of its fields and extras, an exact `SecretRef` kept as one, so a subclass
    reads as the record of its fields. A name that is both a field and an extra, a record or a
    model's extras with a key that is no string, and a value of a type no config holds read as
    `_FOREIGN`."""
    if type(value) is SecretRef:
        return value
    match value:
        case RootModel():
            return _held(value.root)
        case BaseModel():
            fields = {name: getattr(value, name) for name in type(value).model_fields}
            extras = value.__pydantic_extra__ or {}
            if not all(type(key) is str for key in extras):
                return _FOREIGN
            return {
                key: _FOREIGN if key in fields and key in extras else _held(v)
                for key, v in {**fields, **extras}.items()
            }
        case list() | tuple():
            return [_held(v) for v in value]
        case dict() if all(type(key) is str for key in value):
            return {key: _held(v) for key, v in value.items()}
        case _ if type(value) in (type(None), bool, int, float, str):
            return value
        case _:
            return _FOREIGN


def _leaves(tree: Any, at: Path = ()) -> dict[Path, str]:
    """Each leaf of a tree of records under its path, spelled as the digest spells it: `1`,
    `1.0` and `true` differ, and a secret reference differs from a record of its fields. A leaf
    holding `_FOREIGN` is spelled `!foreign`, which no JSON text is."""
    if type(tree) is dict and (tree or not at):
        return {
            leaf: spelling
            for key, child in tree.items()
            for leaf, spelling in _leaves(child, (*at, key)).items()
        }
    return {at: "!foreign" if _holds_foreign(tree) else json.dumps(_tagged(tree), sort_keys=True)}


def _holds_foreign(value: Any) -> bool:
    match value:
        case list():
            return any(_holds_foreign(v) for v in value)
        case dict():
            return any(_holds_foreign(v) for v in value.values())
        case _:
            return value is _FOREIGN
