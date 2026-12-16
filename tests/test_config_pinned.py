"""A config read from the host once, recorded, and served from the tape on replay: the environment
and a profile it selects, layered over a base bound in code."""

from typing import Any

import pytest

from effective.api import Effect, step
from effective.config.combinator import (
    BOOL,
    FLOAT,
    INT,
    SECRET,
    STR,
    Config,
    Mistyped,
    UnboundName,
    Undeclared,
    as_json,
    declare,
    from_json,
    given,
    list_of,
    map_of,
    one_of,
    optional,
    over,
    record,
    spelled,
    union,
    unspelled,
)
from effective.config.host import read, reads
from effective.config.pinned import (
    Environ,
    Profile,
    ReadRequest,
    UnknownProfile,
    Unparsed,
    pin,
    profile,
)
from effective.config.secrets import SecretRef
from effective.contexts import RecordingCtx, ReplayCtx
from effective.domain import CallTool, DomainOp
from effective.handlers.durable import DurableHandler
from effective.layers import compose_domain
from effective.ops import CompositionRefused

REF = SecretRef(scope="firm", name="ledger", purpose="erp")

FIRM = union(
    given("erp", "scripted"),
    given("critic", True),
    given("budget", None, optional(FLOAT)),
    given("note", None, optional(STR)),
    given("models.critic", "scripted"),
    declare("seeds", list_of(INT)),
)


class Refusing:
    """A world with nothing in it: any op that reaches it is a test failure."""

    def run(self, op: DomainOp[Any]) -> Any:
        raise AssertionError(f"the world was asked {op!r}")


def handler(ctx: Any, environ: dict[str, str]) -> DurableHandler:
    return DurableHandler(ctx, compose_domain([reads(environ)], Refusing()))


def shown(config: Config) -> dict[str, Any]:
    """What a run returns of a config: its values and histories by dotted name, as JSON, since a
    durable run stores its result."""
    return {
        ".".join(at): [as_json(config.values[at]), list(config.histories[at])]
        for at in sorted(config.values)
    }


def pinned(source: Environ | Profile, base: Config = FIRM, layer: str = "env"):
    def workflow() -> Effect[dict[str, Any]]:
        return shown((yield from pin("firm.env", source, base, layer=layer)))

    return workflow


ENV = Environ(prefix="FIRM")
SECRETS = given("erp.password", REF)


@pytest.mark.parametrize(
    ("name", "variable"),
    [("erp", "FIRM_ERP"), ("models.critic", "FIRM_MODELS__CRITIC"), ("a_b.c", "FIRM_A_B__C")],
)
def test_a_name_reads_one_variable(name, variable):
    assert ENV.variable(tuple(name.split("."))) == variable


@pytest.mark.parametrize("prefix", ["firm", "FIRM_", "_FIRM", "FI__RM", ""])
def test_a_prefix_is_upper_case_words(prefix):
    with pytest.raises(ValueError, match="prefix"):
        Environ(prefix=prefix)


def test_the_environment_sets_declared_names_as_one_layer():
    environ = {
        "FIRM_ERP": "odoo",
        "FIRM_CRITIC": "false",
        "FIRM_BUDGET": "5.0",
        "FIRM_MODELS__CRITIC": "gpt",
        "FIRM_SEEDS": "[1, 2]",
        "FIRM_OTHER": "ignored",
        "ERP": "ignored",
    }
    live = handler(RecordingCtx(), environ).run(pinned(ENV))
    expected = {
        "erp": "odoo",
        "critic": False,
        "budget": 5.0,
        "models.critic": "gpt",
        "seeds": [1, 2],
    }
    assert {name: live[name] for name in expected} == {
        name: [value, ["env"]] for name, value in expected.items()
    }


def test_an_absent_variable_leaves_the_base():
    live = handler(RecordingCtx(), {}).run(pinned(ENV))
    assert live == shown(FIRM)
    assert live["erp"] == ["scripted", []]


@pytest.mark.parametrize(
    ("variable", "text", "value"),
    [
        ("FIRM_BUDGET", "null", None),
        ("FIRM_BUDGET", "5", 5.0),
        ("FIRM_ERP", "null", "null"),
        ("FIRM_ERP", "[1]", "[1]"),
        ("FIRM_NOTE", "null", None),
        ("FIRM_NOTE", "[1]", "[1]"),
    ],
)
def test_a_string_reads_as_text_and_the_rest_as_json(variable, text, value):
    live = handler(RecordingCtx(), {variable: text}).run(pinned(ENV))
    assert live[variable.removeprefix("FIRM_").lower()] == [value, ["env"]]


@pytest.mark.parametrize(
    ("variable", "text"),
    [("FIRM_CRITIC", "yes"), ("FIRM_CRITIC", "1"), ("FIRM_BUDGET", "true"), ("FIRM_SEEDS", "[1,")],
)
def test_a_variable_its_schema_refuses_is_unparsed(variable, text):
    with pytest.raises(Unparsed):
        handler(RecordingCtx(), {variable: text}).run(pinned(ENV))


def test_a_replay_serves_the_recorded_read_and_reads_nothing():
    ctx = RecordingCtx()
    live = handler(ctx, {"FIRM_ERP": "odoo"}).run(pinned(ENV))
    replayed = DurableHandler(ReplayCtx(ctx.log), Refusing()).run(pinned(ENV))
    assert replayed == live
    assert live["erp"] == ["odoo", ["env"]]


def test_two_reads_in_one_task_are_two_steps():
    def twice() -> Effect[tuple[dict[str, Any], dict[str, Any]]]:
        env = yield from pin("firm.env", ENV, FIRM, layer="env")
        other = yield from pin("firm.other", Environ(prefix="OTHER"), FIRM, layer="other")
        return shown(env), shown(other)

    ctx = RecordingCtx()
    env, other = handler(ctx, {"FIRM_ERP": "odoo", "OTHER_ERP": "live"}).run(twice)
    assert (env["erp"][0], other["erp"][0]) == ("odoo", "live")
    replayed = DurableHandler(ReplayCtx(ctx.log), Refusing()).run(twice)
    assert tuple(replayed) == (env, other)


SIZES = {
    "small": profile(union(given("seeds", [1]), given("critic", False))),
    "large": profile(union(given("seeds", [1, 2, 3]), given("budget", 50.0))),
}
SIZED = Profile(profiles=SIZES)


def test_the_environment_selects_a_profile_layered_whole():
    live = handler(RecordingCtx(), {"EFFECTIVE_PROFILE": "large"}).run(
        pinned(SIZED, layer="profile")
    )
    assert (live["seeds"], live["budget"], live["critic"]) == (
        [[1, 2, 3], ["profile"]],
        [50.0, ["profile"]],
        [True, []],
    )


def test_no_selector_leaves_the_base():
    assert handler(RecordingCtx(), {}).run(pinned(SIZED, layer="profile")) == shown(FIRM)


def test_a_selector_naming_no_profile_is_refused():
    with pytest.raises(UnknownProfile) as refused:
        handler(RecordingCtx(), {"EFFECTIVE_PROFILE": "huge"}).run(pinned(SIZED))
    assert refused.value.known == ("large", "small")
    assert str(refused.value) == "EFFECTIVE_PROFILE names none of large, small"


@pytest.mark.parametrize(
    ("environ", "base", "source"),
    [
        ({"EFFECTIVE_PROFILE": "hunter2"}, FIRM, SIZED),
        ({"FIRM_ERP__PASSWORD": "hunter2"}, SECRETS, ENV),
    ],
)
def test_a_refused_read_keeps_its_value_off_the_tape(environ, base, source):
    ctx = RecordingCtx()
    with pytest.raises(CompositionRefused) as live:
        handler(ctx, environ).run(pinned(source, base=base))
    with pytest.raises(CompositionRefused) as replayed:
        DurableHandler(ReplayCtx(ctx.log), Refusing()).run(pinned(source, base=base))
    seen = f"{live.value} {live.value.args} {replayed.value} {replayed.value.args} {ctx.log}"
    assert "hunter2" not in seen


def test_an_integer_too_long_to_convert_is_unparsed_and_recorded():
    ctx = RecordingCtx()
    with pytest.raises(Unparsed):
        handler(ctx, {"FIRM_SEEDS": "[" + "9" * 5000 + "]"}).run(pinned(ENV))
    assert ctx.log


def test_a_replay_uses_the_profile_as_it_was_recorded():
    ctx = RecordingCtx()
    live = handler(ctx, {"EFFECTIVE_PROFILE": "small"}).run(pinned(SIZED, layer="profile"))
    changed = Profile(profiles={"small": profile(given("seeds", [9]))})
    replayed = DurableHandler(ReplayCtx(ctx.log), Refusing()).run(pinned(changed, layer="profile"))
    assert replayed == live
    assert replayed["seeds"] == [[1], ["profile"]]


def test_a_profile_binding_a_name_the_base_lacks_is_refused_by_its_layer():
    region = Profile(profiles={"eu": profile(given("region", "eu-west"))})
    with pytest.raises(Undeclared) as refused:
        handler(RecordingCtx(), {"EFFECTIVE_PROFILE": "eu"}).run(pinned(region, layer="profile"))
    assert (refused.value.names, refused.value.layer) == ((("region",),), "profile")


SCHEMAS = [
    BOOL,
    INT,
    FLOAT,
    STR,
    SECRET,
    optional(INT),
    list_of(optional(STR)),
    record(p=INT, q=list_of(record(r=SECRET))),
    map_of(record(r=INT)),
    one_of("kind", {"a": record(), "b-c": record(r=map_of(STR))}),
]


@pytest.mark.parametrize("schema", SCHEMAS)
def test_a_schema_reads_back_as_spelled(schema):
    assert unspelled(spelled(schema)) == schema


@pytest.mark.parametrize(
    "spelling",
    [
        "integer",
        {"optional": "x"},
        {"tuple": "int"},
        1,
        {"optional": "int", "list": "str"},
        {"one_of": {"tag": "kind", "cases": {"a": "int"}}},
        {"one_of": {"tag": "kind", "cases": {}, "extra": 1}},
    ],
)
def test_an_unknown_spelling_is_refused(spelling):
    with pytest.raises(ValueError, match="no schema"):
        unspelled(spelling)


@pytest.mark.parametrize(
    ("value", "schema"),
    [
        (REF, SECRET),
        (None, optional(SECRET)),
        ([REF, None], list_of(optional(SECRET))),
        ({"p": 1, "q": [{"r": REF}]}, record(p=INT, q=list_of(record(r=SECRET)))),
    ],
)
def test_a_value_reads_back_from_json_at_its_schema(value, schema):
    assert from_json(("v",), schema, as_json(value)) == value


@pytest.mark.parametrize(
    ("raw", "schema"),
    [
        ({"scope": "firm"}, SECRET),
        ("ref", SECRET),
        ({"p": 1}, record(p=INT, q=STR)),
        ([1, "x"], list_of(INT)),
        (True, FLOAT),
        (10**400, FLOAT),
    ],
)
def test_json_its_schema_refuses_is_mistyped(raw, schema):
    with pytest.raises(Mistyped):
        from_json(("v",), schema, raw)


def test_a_secret_reference_reads_from_the_environment_as_json():
    base = given("erp.password", REF)
    other = SecretRef(scope="firm", name="ledger", purpose="audit")
    environ = {"FIRM_ERP__PASSWORD": '{"scope": "firm", "name": "ledger", "purpose": "audit"}'}
    live = handler(RecordingCtx(), environ).run(pinned(ENV, base=base))
    assert from_json(("erp", "password"), SECRET, live["erp.password"][0]) == other


class Answering:
    def run(self, op: DomainOp[Any]) -> Any:
        assert isinstance(op, CallTool)
        return f"{op.name} answered"


def test_the_reader_passes_every_other_call_on():
    def workflow() -> Effect[str]:
        return (yield from step("other", CallTool(name="other", result_schema=str)))

    world = compose_domain([reads({})], Answering())
    assert DurableHandler(RecordingCtx(), world).run(workflow) == "other answered"


@pytest.mark.parametrize(
    ("environ", "base", "refusal"),
    [
        ({"FIRM_CRITIC": "yes"}, FIRM, Unparsed),
        ({"FIRM_ERP__PASSWORD": "hunter2"}, SECRETS, Unparsed),
        ({"EFFECTIVE_PROFILE": "huge"}, FIRM, UnknownProfile),
    ],
)
def test_a_read_the_tool_refuses_is_recorded_and_replays_as_refused(environ, base, refusal):
    source = SIZED if "EFFECTIVE_PROFILE" in environ else ENV
    ctx = RecordingCtx()
    with pytest.raises(refusal):
        handler(ctx, environ).run(pinned(source, base=base))
    with pytest.raises(refusal):
        DurableHandler(ReplayCtx(ctx.log), Refusing()).run(pinned(source, base=base))


def test_a_refused_variable_names_itself():
    ctx = RecordingCtx()
    with pytest.raises(Unparsed) as refused:
        handler(ctx, {"FIRM_ERP__PASSWORD": "hunter2"}).run(pinned(ENV, base=SECRETS))
    assert "FIRM_ERP__PASSWORD" in str(refused.value)
    assert "hunter2" not in f"{refused.value} {refused.value.args} {ctx.log}"


def test_each_read_is_keyed_by_its_subject():
    def twice() -> Effect[None]:
        yield from pin("firm.env", ENV, FIRM, layer="env")
        yield from pin("firm.other", ENV, FIRM, layer="other")

    ctx = RecordingCtx()
    handler(ctx, {}).run(twice)
    assert [key.stored() for key in ctx.log] == [
        "governed",
        "step;tool;config:firm.env",
        "step;tool;config:firm.other",
    ]


def test_a_profile_read_records_the_profile_chosen():
    request = ReadRequest(subject="s", source=SIZED, schemas={})
    assert read(request, {"EFFECTIVE_PROFILE": "small"}).chosen == "small"


def test_a_read_keeps_the_layers_already_on_the_base():
    layered = over(FIRM, given("erp", "live"), layer="code")
    live = handler(RecordingCtx(), {"FIRM_ERP": "odoo"}).run(pinned(ENV, base=layered))
    assert live["erp"] == ["odoo", ["code", "env"]]


@pytest.mark.parametrize("bindings", [{"extra": None}, {"extra": []}, {"extra": 1}])
def test_a_profile_binding_an_undeclared_name_is_undeclared_whatever_its_value(bindings):
    region = Profile(profiles={"eu": bindings})
    with pytest.raises(Undeclared) as refused:
        handler(RecordingCtx(), {"EFFECTIVE_PROFILE": "eu"}).run(pinned(region, layer="profile"))
    assert refused.value.layer == "profile"


def test_a_profile_holds_bindings_only():
    with pytest.raises(UnboundName):
        profile(union(given("seeds", [1]), declare("region", STR)))
