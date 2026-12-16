"""A map and a one_of in the config algebra. A name declared at `map_of(...)` is a family: each
key is a name of its own, so a layer sets the keys it names and keeps the rest, `union` meets
the keys pointwise, and each key has its own history. A `one_of` is a record whose tag names its
shape, set whole."""

import pytest
from pydantic import BaseModel, ConfigDict

from effective import config as cfg
from effective.cli import command, configurable
from effective.command import run
from effective.config.carried import ConfigDrift, carried, config_of
from effective.config.combinator import (
    INT,
    STR,
    Config,
    Conflict,
    Malformed,
    Mistyped,
    NameCollision,
    Undeclared,
    declare,
    digest,
    from_json,
    given,
    history,
    map_of,
    one_of,
    optional,
    over,
    record,
    resolve,
    union,
)
from effective.config.files import layered

LIMITS = map_of(INT)
SHAPE = one_of("kind", {"circle": record(r=INT), "box": record(w=INT, h=INT)})


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limits: dict[str, int]


def test_a_map_is_bound_as_a_member_per_key():
    bound = given("limits", {"rent": 5, "food": 2}, LIMITS)
    assert dict(bound.families) == {("limits",): INT}
    assert bound.names() == (("limits",), ("limits", "food"), ("limits", "rent"))
    assert (bound.value("limits.rent"), bound.value("limits.food")) == (5, 2)


def test_a_layer_sets_the_keys_it_names_and_keeps_the_rest():
    base = over(
        declare("limits", LIMITS), given("limits", {"rent": 5, "food": 2}, LIMITS), layer="a"
    )
    changed = over(base, given("limits", {"food": 3, "fuel": 1}, LIMITS), layer="b")
    assert resolve(changed, Limits).limits == {"rent": 5, "food": 3, "fuel": 1}
    assert [history(changed, f"limits.{key}") for key in ("rent", "food", "fuel")] == [
        ("a",),
        ("a", "b"),
        ("b",),
    ]


def test_a_layer_sets_one_member_by_its_own_name():
    base = over(declare("limits", LIMITS), given("limits.rent", 5), layer="a")
    assert resolve(base, Limits).limits == {"rent": 5}


def test_a_family_with_no_members_resolves_to_an_empty_map():
    assert resolve(declare("limits", LIMITS), Limits).limits == {}


@pytest.mark.parametrize(
    ("name", "value", "refused"),
    [
        pytest.param("limits.rent", "five", Undeclared, id="a member at another schema"),
        pytest.param("limits.rent.extra", 1, Undeclared, id="two segments below"),
        pytest.param("limits", {"Rent": 1}, Mistyped, id="a key not a segment"),
    ],
)
def test_a_layer_outside_the_family_s_members_is_refused(name, value, refused):
    schema = LIMITS if name == "limits" else None
    with pytest.raises(refused):
        over(declare("limits", LIMITS), given(name, value, schema), layer="a")


def test_union_meets_a_family_pointwise():
    rent, food = given("limits", {"rent": 5}, LIMITS), given("limits", {"food": 2}, LIMITS)
    assert union(rent, food) == given("limits", {"rent": 5, "food": 2}, LIMITS)
    with pytest.raises(Conflict):
        union(rent, given("limits", {"rent": 6}, LIMITS))


def test_the_digest_reads_a_family_as_its_members():
    assert digest(given("limits", {"rent": 5}, LIMITS)) == digest(given("limits.rent", 5))


def test_the_digest_names_a_family_with_no_members_as_the_empty_map_it_resolves_to():
    class Settings(BaseModel):
        settings: dict[str, dict[str, int]]

    x, y = declare("settings.x", LIMITS), declare("settings.y", LIMITS)
    assert resolve(x, Settings).settings != resolve(y, Settings).settings
    assert digest(x) != digest(y)
    assert digest(x) == digest(given("settings.x", {}, record()))


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("schemas", "values", "families", "refused"),
    [
        pytest.param({}, {("x",): {"a": 1}}, {("x",): INT}, Undeclared, id="a family bound whole"),
        pytest.param(
            {("x",): record(a=INT), ("x", "a"): INT}, {}, {}, NameCollision, id="a record"
        ),
        pytest.param({("x", "a"): STR}, {}, {("x",): INT}, Mistyped, id="another schema"),
        pytest.param({("x", "a", "b"): INT}, {}, {("x",): INT}, NameCollision, id="two below"),
        pytest.param({("x",): INT}, {}, {("x",): INT}, NameCollision, id="a name and a family"),
        pytest.param({("x",): INT}, {}, {("x", "y"): INT}, NameCollision, id="under a name"),
        pytest.param({}, {}, {("x",): INT, ("x", "y"): INT}, NameCollision, id="nested families"),
    ],
)
def test_a_config_no_combinator_builds_is_refused(schemas, values, families, refused):
    with pytest.raises(refused):
        Config(schemas, values, dict.fromkeys(values, ()), families)


@pytest.mark.adversarial
def test_union_refuses_a_member_at_another_schema_however_it_is_grouped():
    family, wrong, right = (
        declare("limits", LIMITS),
        given("limits.z", "wrong"),
        given("limits.a", 1),
    )
    for grouped in (
        lambda: union(union(family, wrong), right),
        lambda: union(family, union(wrong, right)),
    ):
        with pytest.raises(Mistyped):
            grouped()


def test_a_map_inside_a_family_is_one_value_of_each_member():
    class Nested(BaseModel):
        limits: dict[str, dict[str, int]]

    nested = map_of(LIMITS)
    bound = given("limits", {"a": {"b": 1}}, nested)
    assert resolve(bound, Nested).limits == {"a": {"b": 1}}
    read = layered(declare("limits", nested), {"limits": {"a": {"b": 1}}}, layer="base.yaml")
    replaced = layered(read, {"limits.a": {"c": 2}}, layer="prod.yaml")
    assert resolve(replaced, Nested).limits == {"a": {"c": 2}}


def test_a_run_reads_back_the_members_a_layer_added_to_its_family():
    base = declare("limits", LIMITS)
    spawned = layered(base, {"limits": {"rent": 5}}, layer="base.yaml")
    assert config_of(carried({}, spawned), base) == spawned
    with pytest.raises(ConfigDrift):
        config_of(carried({}, spawned), declare("limits", map_of(STR)))


def test_a_family_is_set_whole_by_its_flag_and_shown_with_its_members(capsys):
    seen = []
    main = command(
        declare("limits", LIMITS), Limits, lambda resolved: seen.append(resolved.limits)
    )
    main(["--limits", '{"rent": 5}'])
    assert seen == [{"rent": 5}]
    assert run(configurable(main), ["config", "show", "--limits", '{"rent": 5}']) == 0
    rows = {
        line.split("|")[1].strip(): line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("|")
    }
    assert "family of rent" in rows["`limits`"]
    assert "| cli " in rows["`limits.rent`"]


def test_the_config_package_offers_map_of_and_one_of():
    stores = cfg.declare("stores", cfg.map_of(cfg.one_of("kind", {"a": cfg.record(at=cfg.STR)})))
    assert stores.names() == (("stores",),)


def test_a_yaml_layer_sets_a_family_s_members_among_its_map_or_by_their_own_key():
    base = declare("limits", LIMITS)
    nested = layered(base, {"limits": {"rent": 5}}, layer="base.yaml")
    dotted = layered(nested, {"limits.food": 2}, layer="prod.yaml")
    assert resolve(dotted, Limits).limits == {"rent": 5, "food": 2}


@pytest.mark.parametrize(
    ("value", "admitted"),
    [
        ({"kind": "circle", "r": 2}, True),
        ({"kind": "box", "w": 1, "h": 2}, True),
        ({"kind": "box", "r": 2}, False),
        ({"kind": "triangle", "r": 2}, False),
        ({"r": 2}, False),
        ({"kind": 1, "r": 2}, False),
    ],
)
def test_a_one_of_admits_the_shape_its_tag_names(value, admitted):
    assert SHAPE.admits(value) is admitted


def test_a_one_of_is_set_whole_by_a_layer():
    base = given("shape", {"kind": "box", "w": 1, "h": 2}, SHAPE)
    changed = over(base, given("shape", {"kind": "circle", "r": 3}, SHAPE), layer="a")
    assert changed.value("shape") == {"kind": "circle", "r": 3}


@pytest.mark.parametrize(
    "raw",
    [{"kind": "circle", "r": "2"}, {"kind": [], "r": 2}, {"kind": {}, "r": 2}],
    ids=["a field at another schema", "a list as the tag", "a map as the tag"],
)
def test_a_one_of_reads_json_by_its_case_and_refuses_what_none_admits(raw):
    assert from_json(("shape",), SHAPE, {"kind": "circle", "r": 2}) == {"kind": "circle", "r": 2}
    with pytest.raises(Mistyped):
        from_json(("shape",), SHAPE, raw)


@pytest.mark.parametrize(
    "cases",
    [{"a": INT}, {"": record(r=INT)}, {"a": record(kind=INT)}],
    ids=["a case not a record", "an empty case", "a case naming the tag"],
)
def test_a_one_of_takes_named_records_that_leave_the_tag_to_it(cases):
    with pytest.raises((Malformed, NameCollision)):
        one_of("kind", cases)


def test_disjoint_family_updates_can_depend_on_their_order():
    """A member one update declares is the base the other's expansion reads, so two updates that
    bind disjoint names need not commute, unlike `over` without families."""
    base = declare("limits", map_of(INT))
    declares = declare("limits.a", INT)
    binds = given("limits.a", 1, optional(INT))
    assert over(over(base, declares, layer="B"), binds, layer="C").values == {("limits", "a"): 1}
    with pytest.raises(Undeclared):
        over(over(base, binds, layer="C"), declares, layer="B")
