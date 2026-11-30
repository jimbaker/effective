"""The config combinator's values, refusals and resolution: what a law test over integers cannot
reach. The laws themselves are in `test_config_laws.py`."""

import json
from decimal import Decimal
from typing import Any

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_serializer,
    field_validator,
    model_validator,
)

from effective.config.combinator import (
    BOOL,
    FLOAT,
    INT,
    SECRET,
    STR,
    Config,
    Malformed,
    Mistyped,
    NameCollision,
    Record,
    Reshaped,
    Scalar,
    UnboundName,
    Undeclared,
    bindings,
    declare,
    digest,
    given,
    history,
    list_of,
    optional,
    over,
    record,
    resolve,
    union,
    within,
)
from effective.config.secrets import SecretRef

REF = SecretRef(scope="firm", name="ledger", purpose="erp")


@pytest.mark.parametrize(
    ("value", "schema"),
    [
        (True, BOOL),
        (1, INT),
        (1.0, FLOAT),
        ("x", STR),
        (None, optional(FLOAT)),
        (2.5, optional(FLOAT)),
        ([1, 2], list_of(INT)),
        ([], list_of(INT)),
        ({"p": 1, "q": "x"}, record(p=INT, q=STR)),
    ],
)
def test_a_schema_admits_its_values(value, schema):
    assert given("v", value, schema).value("v") == value


@pytest.mark.parametrize(
    ("value", "schema"),
    [
        (True, INT),
        (1, FLOAT),
        (1, BOOL),
        (None, FLOAT),
        ([1, "x"], list_of(INT)),
        ({"p": 1}, record(p=INT, q=STR)),
        ({"p": 1, "q": "x", "r": 2}, record(p=INT, q=STR)),
    ],
)
def test_a_schema_refuses_what_it_does_not_name(value, schema):
    with pytest.raises(Mistyped):
        given("v", value, schema)


@pytest.mark.parametrize("value", [None, [], [1, "x"]])
def test_a_value_that_implies_no_schema_needs_one(value):
    with pytest.raises(Mistyped):
        given("v", value)


def test_a_layer_is_checked_against_the_bases_schema():
    budget = given("budget", None, optional(FLOAT))
    assert over(budget, given("budget", 5.0), layer="cli").value("budget") == 5.0
    with pytest.raises(Mistyped):
        over(budget, given("budget", 5), layer="cli")


def test_a_layer_keeps_the_bases_schema():
    """A layer binding 5.0 infers `FLOAT`; the base's `optional(FLOAT)` stays, so a later layer
    may still set `None`."""
    budget = over(given("budget", None, optional(FLOAT)), given("budget", 5.0), layer="cli")
    cleared = over(budget, given("budget", None, optional(FLOAT)), layer="env")
    assert cleared.value("budget") is None


def test_a_layer_declaring_a_name_the_base_lacks_is_refused():
    with pytest.raises(Undeclared):
        over(given("x", 1), declare("y", INT), layer="L")


@pytest.mark.parametrize("name", ["Models", "a..b", "a__b", "_a", "a-b", ""])
def test_a_name_is_a_dotted_path_of_segments(name):
    with pytest.raises(NameCollision):
        given(name, 1)


def test_a_name_is_either_a_record_or_its_leaves():
    with pytest.raises(NameCollision):
        union(given("models", {"critic": "x"}), given("models.critic", "y"))
    with pytest.raises(NameCollision):
        union(declare("models", STR), declare("models.critic", STR))
    leaves = union(given("models.critic", "x"), given("models.proposer", "y"))
    assert leaves.names() == (("models", "critic"), ("models", "proposer"))


X = ("x",)


class Lenient(Scalar):
    """A scalar that admits `True` as an `int`, which would let `1` and `True` compare equal."""

    def admits(self, value: Any) -> bool:
        return type(value) in (int, bool)


@pytest.mark.parametrize(
    ("schemas", "values", "histories", "refusal"),
    [
        ({X: INT}, {X: 1}, {}, Malformed),
        ({}, {X: 1}, {X: ()}, Undeclared),
        ({X: INT}, {}, {X: ("a",)}, Malformed),
        ({X: INT}, {X: 1}, {X: "a"}, Malformed),
        ({X: INT}, {X: "oops"}, {X: ()}, Mistyped),
        ({X: INT}, {X: True}, {X: ()}, Mistyped),
        ({X: int}, {}, {}, Malformed),
        ({X: optional(int)}, {}, {}, Malformed),  # ty: ignore[invalid-argument-type]
        ({X: INT}, {X: 1}, {X: (1,)}, Malformed),
        ({X: Lenient("int")}, {}, {}, Malformed),
        ({X: Scalar("integer")}, {}, {}, Malformed),
        ({X: Record([("p", INT)])}, {}, {}, Malformed),  # ty: ignore[invalid-argument-type]
        ({X: Record(((1, INT),))}, {}, {}, Malformed),  # ty: ignore[invalid-argument-type]
        ({X: Record((("p",),))}, {}, {}, Malformed),  # ty: ignore[invalid-argument-type]
        ({X: Record(None)}, {}, {}, Malformed),  # ty: ignore[invalid-argument-type]
        ({X: Record((("q", INT), ("p", INT)))}, {}, {}, Malformed),
        ({X: Record((("p", INT), ("p", INT)))}, {}, {}, Malformed),
        ({("X",): INT}, {}, {}, NameCollision),
        ({(): INT}, {}, {}, NameCollision),
        ({"x": INT}, {}, {}, NameCollision),
        ({(1,): INT}, {}, {}, NameCollision),
    ],
    ids=[
        "a value with no history",
        "a value with no schema",
        "a history with no value",
        "a history that is no tuple of layers",
        "a value its schema refuses",
        "a bool under INT",
        "a type for a schema",
        "a type inside a schema",
        "a history whose layers are no names",
        "a schema subclass that admits more",
        "a scalar of no kind",
        "a record whose fields can change",
        "a record field named by no string",
        "a record field with no schema",
        "a record with no fields",
        "a record whose fields are out of order",
        "a record naming one field twice",
        "a segment out of the grammar",
        "the empty path",
        "a string for a path",
        "a segment that is no string",
    ],
)
def test_a_config_built_by_hand_holds_what_the_combinators_would(
    schemas, values, histories, refusal
):
    with pytest.raises(refusal) as refused:
        Config(schemas, values, histories)
    assert str(refused.value)


def test_declare_refuses_what_is_no_schema():
    with pytest.raises(Malformed):
        declare("x", int)  # ty: ignore[invalid-argument-type]


def test_two_parts_declaring_one_name_at_two_schemas_refuse():
    with pytest.raises(Mistyped):
        union(declare("x", INT), declare("x", optional(INT)))


def test_equality_sees_schemas_and_the_digest_does_not():
    plain, maybe = given("x", 1), given("x", 1, optional(INT))
    assert plain != maybe
    assert digest(plain) == digest(maybe)


def test_a_secret_reference_never_reads_as_a_record():
    as_record = given("p", REF.model_dump(), record(name=STR, purpose=STR, scope=STR))
    assert digest(given("p", REF)) != digest(as_record)


def test_a_record_cannot_take_a_secret_references_canonical_shape():
    with pytest.raises(Mistyped):
        given("p", {"$secret": REF.model_dump()})


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_float_is_finite(value):
    with pytest.raises(Mistyped):
        given("x", value)


class Leg(BaseModel):
    p: int
    q: int


class Legs(BaseModel):
    legs: list[Leg]


def test_a_records_key_order_inside_a_list_never_reshapes_it():
    """The model holds its fields in their declared order, and the config in the given one."""
    config = given("legs", [{"q": 2, "p": 1}])
    assert resolve(config, Legs) == Legs(legs=[Leg(p=1, q=2)])


SURROGATES = chr(0xD83D) + chr(0xDE00)
"""The two surrogates JSON writes for U+1F600, as two characters of a Python string."""


@pytest.mark.parametrize(
    "bound",
    [
        lambda text: text,
        lambda text: [text],
        lambda text: {"k": text},
        lambda text: SecretRef(scope="s", name=text, purpose="p"),
    ],
)
def test_two_surrogates_are_the_character_they_encode(bound):
    """A record reads the two back as the character, so a config holds it from the start: a replay
    composes the values the first run did, and a union's result ignores the order of its parts."""
    pair, character = (given("x", bound(text)) for text in (SURROGATES, chr(0x1F600)))
    assert pair == character == union(pair, character) == union(character, pair)
    assert pair.value("x") == bound(chr(0x1F600))
    assert digest(pair) == digest(character)
    assert json.loads(json.dumps(bindings(pair))) == bindings(pair)


def test_a_lone_surrogate_is_kept():
    assert given("x", chr(0xDC80)).value("x") == chr(0xDC80)


def test_signed_zero_is_one_value():
    plus, minus = given("x", 0.0), given("x", -0.0)
    assert plus == minus
    assert hash(plus) == hash(minus)
    assert union(plus, minus) == plus


def test_a_subclass_of_a_value_is_not_the_value():
    class Label(str):
        pass

    class Scoped(SecretRef):
        pass

    for text in (Label("x"), Label("é")):
        with pytest.raises(Mistyped):
            Config({X: STR}, {X: text}, {X: ()})
    with pytest.raises(Mistyped):
        Config({X: SECRET}, {X: Scoped(scope="s", name="n", purpose="p")}, {X: ()})


def test_nothing_a_caller_holds_changes_a_config():
    config = given("l", [1])
    composed = (union(config), within("n", config), over(config, given("l", [2]), layer="L"))
    with pytest.raises(AttributeError):
        config.values[("l",)].append(2)  # ty: ignore[unresolved-attribute]
    with pytest.raises(TypeError):
        config.values[("l",)] = [3]  # ty: ignore[invalid-assignment]
    read = config.value("l")
    assert isinstance(read, list)
    read.append(2)
    held = [c.value(n) for c, n in zip(composed, ("l", "n.l", "l"), strict=True)]
    assert (config.value("l"), held) == ([1], [[1], [1], [2]])


def test_a_given_value_is_a_copy():
    items: list[int] = [1, 2]
    config = given("l", items)
    items.append(3)
    read = config.value("l")
    assert read == [1, 2]
    assert isinstance(read, list)
    read.append(4)
    assert config.value("l") == [1, 2]


def test_history_records_each_layer_in_order():
    base = union(given("erp", "scripted"), given("case", "clean"))
    layered = over(over(base, given("erp", "live"), layer="live"), given("erp", "x"), layer="cli")
    assert (history(layered, "erp"), history(layered, "case")) == (("live", "cli"), ())


def test_union_merges_differing_histories_of_one_binding_in_sorted_order():
    a = over(given("x", 1), given("x", 2), layer="live")
    b = over(given("x", 0), given("x", 2), layer="cli")
    assert history(union(a, b), "x") == history(union(b, a), "x") == ("cli", "live")


TWICE = over(over(given("x", 1), given("x", 2), layer="z"), given("x", 3), layer="a")
REPEATED = over(over(given("x", 1), given("x", 2), layer="l"), given("x", 3), layer="l")


@pytest.mark.parametrize(
    ("parts", "layers"),
    [
        ((TWICE, TWICE), ("z", "a")),
        ((TWICE, given("x", 3)), ("z", "a")),
        ((given("x", 3), TWICE), ("z", "a")),
        ((REPEATED, given("x", 3)), ("l", "l")),
        ((given("x", 3), REPEATED), ("l", "l")),
    ],
    ids=[
        "the same chain",
        "a plain given after",
        "a plain given before",
        "a repeated layer, given after",
        "a repeated layer, given before",
    ],
)
def test_union_keeps_a_chain_of_layers_in_the_order_applied(parts, layers):
    assert history(union(*parts), "x") == layers


def test_within_prefixes_every_name_whole():
    nested = within("horizon", union(given("seed", 7), declare("paths.count", INT)))
    assert nested.names() == (("horizon", "paths", "count"), ("horizon", "seed"))


class Models(BaseModel):
    proposer: str
    critic: str


class Firm(BaseModel):
    case: str
    critic: bool
    models: Models
    erp: dict[str, SecretRef]


FIRM = union(
    given("case", "sla-cap"),
    given("critic", True),
    given("models.proposer", "scripted"),
    given("models.critic", "scripted"),
    given("erp.password", REF),
)


class Loose(BaseModel):
    held: Any


def test_a_resolved_model_holds_a_copy():
    config = given("held", [1])
    resolve(config, Loose).held.append(2)
    assert config.value("held") == [1]


def test_resolve_builds_nested_objects_from_dotted_names():
    firm = resolve(FIRM, Firm)
    assert firm.models == Models(proposer="scripted", critic="scripted")
    assert firm.erp["password"] == REF


def test_resolve_refuses_a_hole():
    with pytest.raises(UnboundName) as refused:
        resolve(union(FIRM, declare("budget", optional(FLOAT))), Firm)
    assert refused.value.names == (("budget",),)


@pytest.mark.parametrize(
    ("config", "names"),
    [
        (union(FIRM, given("extra", 1)), (("extra",),)),
        (
            union(
                given("case", "x"),
                given("models.proposer", "s"),
                given("models.critic", "s"),
                given("erp.password", REF),
            ),
            (("critic",),),
        ),
    ],
)
def test_resolve_refuses_names_the_model_and_the_config_do_not_share(config, names):
    with pytest.raises(Undeclared) as refused:
        resolve(config, Firm)
    assert refused.value.names == names


class Flag(BaseModel):
    x: bool


class Ratio(BaseModel):
    x: float


class Defaulted(BaseModel):
    x: int
    y: int = 3


class Doubled(BaseModel):
    x: int

    @field_validator("x")
    @classmethod
    def _doubled(cls, x: int) -> int:
        return 2 * x


class Nested(BaseModel):
    inner: Defaulted


class DoubledBefore(BaseModel):
    x: int

    @model_validator(mode="before")
    @classmethod
    def _doubled(cls, data: dict[str, Any]) -> dict[str, Any]:
        data["x"] *= 2
        return data


class Hidden(BaseModel):
    x: int
    y: int = Field(default=3, exclude=True)


class DoubledAndDumpedBack(Doubled):
    @field_serializer("x")
    def _halved(self, x: int) -> int:
        return x // 2


class Ref(BaseModel):
    x: SecretRef


class Ignoring(BaseModel):
    model_config = ConfigDict(extra="ignore")
    p: int


class NestedIgnoring(BaseModel):
    inner: Ignoring


class Decimalized(BaseModel):
    x: Any

    @field_validator("x")
    @classmethod
    def _decimal(cls, x: Any) -> Decimal:
        return Decimal("1")


class Rekeyed(BaseModel):
    x: Any

    @field_validator("x")
    @classmethod
    def _rekeyed(cls, x: Any) -> list[dict[Any, int]]:
        return [{None: 1}]


class RekeyedExtra(BaseModel):
    model_config = ConfigDict(extra="allow")

    def model_post_init(self, context: Any) -> None:
        extras: dict[Any, Any] = self.__pydantic_extra__ or {}
        extras[None] = extras.pop("null")


class RekeyedExtras(BaseModel):
    x: list[RekeyedExtra]


class ConcealedRef(SecretRef):
    @field_serializer("scope")
    def _concealed(self, scope: str) -> str:
        return "firm"


class Rescoped(BaseModel):
    x: SecretRef

    @field_validator("x")
    @classmethod
    def _rescoped(cls, x: SecretRef) -> SecretRef:
        return ConcealedRef(scope="other", name=x.name, purpose=x.purpose)


class ShadowedByExtra(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)
    x: int = Field(alias="external")

    @model_validator(mode="before")
    @classmethod
    def _aliased(cls, data: dict[str, Any]) -> dict[str, Any]:
        return {**data, "external": 2}


def test_resolve_refuses_a_value_of_another_type_than_the_field():
    with pytest.raises(ValidationError, match="x"):
        resolve(given("x", 1), Flag)


@pytest.mark.parametrize(
    ("config", "model", "names"),
    [
        (given("x", 1), Ratio, (("x",),)),
        (given("x", 1), Defaulted, (("y",),)),
        (given("x", 1), Doubled, (("x",),)),
        (given("inner.x", 1), Nested, (("inner", "y"),)),
        (given("x", 1), DoubledBefore, (("x",),)),
        (given("x", 1), Hidden, (("y",),)),
        (given("x", 1), DoubledAndDumpedBack, (("x",),)),
        (
            given("x", REF.model_dump()),
            Ref,
            (("x",), ("x", "name"), ("x", "purpose"), ("x", "scope")),
        ),
        (union(given("inner.p", 1), given("inner.q", 2)), NestedIgnoring, (("inner", "q"),)),
        (given("x", "Decimal('1')"), Decimalized, (("x",),)),
        (given("x", REF), Rescoped, (("x",), ("x", "name"), ("x", "purpose"), ("x", "scope"))),
        (given("x", 1), ShadowedByExtra, (("x",),)),
        (given("x", [{"null": 1}]), Rekeyed, (("x",),)),
        (given("x", [{"null": 1}]), RekeyedExtras, (("x",),)),
    ],
    ids=[
        "an int made a float",
        "a default",
        "a validator's change",
        "a nested default",
        "a change before validation",
        "a default kept out of the dump",
        "a change a serializer undoes",
        "a record made a secret reference",
        "a nested name dropped",
        "a value outside the config's values",
        "a secret reference's subclass",
        "a field an extra shadows",
        "a record key of another type",
        "an extra's key of another type",
    ],
)
def test_resolve_refuses_a_model_holding_other_values_than_the_config(config, model, names):
    with pytest.raises(Reshaped) as refused:
        resolve(config, model)
    assert refused.value.names == names
