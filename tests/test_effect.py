"""An op's effect: what it would do to the world, in the canonical form an approval is about."""

import subprocess
import sys
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import GenericAlias
from typing import Any, get_args, get_origin
from uuid import uuid4

import pytest
from _authority import settling
from _conformance import Fault
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    computed_field,
    create_model,
    field_serializer,
)
from pydantic_core import to_jsonable_python

from effective import call_tool, permission
from effective.api import await_event, claim_ledger
from effective.domain import AskLLM, CallTool, Judge
from effective.govern import ApprovalRequest, GateState, Park, govern
from effective.handlers.admission import witness
from effective.handlers.base import UnshowableEffect, digest_atom, effect_digest, effect_of
from effective.handlers.durable import DurableHandler
from effective.keys import Key, Segment, compose_key
from effective.ops import (
    Addressing,
    AppendLedgerRow,
    AwaitEvent,
    Gather,
    LedgerRow,
    Race,
    ReadLedgerRow,
    Respawn,
    Scoped,
    SleepUntil,
    Step,
    StoreArtifact,
    WorkflowOp,
)
from effective.parked import answer
from effective.refusals import CompositionRefused

WHEN = datetime(2026, 10, 10, tzinfo=UTC)


def _charge(amount: float) -> Step[Any]:
    return Step("charge", CallTool("charge", dict, {"amount": amount}))


# Each arm twice, differing only in what the op would do. A control op's pair differs too, and
# its effect is None for both, since its key already names it.
PAIRS: dict[type, tuple[WorkflowOp, WorkflowOp]] = {
    Step: (_charge(5), _charge(5_000_000)),
    AppendLedgerRow: (
        AppendLedgerRow(LedgerRow(event_id=Key.parse("e1"), kind="charge", amount=5)),
        AppendLedgerRow(LedgerRow(event_id=Key.parse("e1"), kind="charge", amount=6)),
    ),
    ReadLedgerRow: (ReadLedgerRow(Key.parse("e1")), ReadLedgerRow(Key.parse("e2"))),
    StoreArtifact: (StoreArtifact("a", "text/plain"), StoreArtifact("b", "text/plain")),
    SleepUntil: (SleepUntil(WHEN), SleepUntil(WHEN.replace(day=11))),
    Respawn: (
        Respawn(task="t", generation=1, state={"n": 1}, params={}, run_id="r"),
        Respawn(task="t", generation=1, state={"n": 2}, params={}, run_id="r"),
    ),
    AwaitEvent: (AwaitEvent(Key.parse("review:a"), dict), AwaitEvent(Key.parse("review:b"), dict)),
    Gather: (Gather(branches=()), Gather(branches=(lambda: None,))),
    Race: (
        Race(want=1, branches=(lambda: None, lambda: None)),
        Race(want=2, branches=(lambda: None, lambda: None)),
    ),
    Scoped: (Scoped(Key.parse("s:a"), lambda: None), Scoped(Key.parse("s:b"), lambda: None)),
}
CONTROL = {Gather, Race, Scoped}


def test_every_arm_of_the_op_union_is_placed():
    arms = {get_origin(arm) or arm for arm in get_args(WorkflowOp.__value__)}
    assert arms == set(PAIRS)


@pytest.mark.parametrize("arm", list(PAIRS), ids=lambda arm: arm.__name__)
def test_an_effect_tells_apart_two_ops_that_would_act_differently(arm):
    first, second = PAIRS[arm]
    if arm in CONTROL:
        assert effect_of(first) is effect_of(second) is None
    else:
        assert effect_of(first) != effect_of(second)


@pytest.mark.parametrize(
    "changed",
    [{"deadline": WHEN}, {"addressing": Addressing.ABSOLUTE}, {"schema": list[dict]}],
    ids=["deadline", "addressing", "schema"],
)
def test_an_approval_of_a_wait_does_not_cover_the_wait_changed(changed):
    wait = AwaitEvent(Key.parse("review:a"), dict)
    assert effect_digest(wait) != effect_digest(replace(wait, **changed))


@pytest.mark.parametrize(
    "op",
    [SleepUntil, lambda when: AwaitEvent(Key.parse("review:a"), dict, deadline=when)],
    ids=["sleep", "wait"],
)
def test_an_approval_of_an_instant_covers_it_in_any_zone_and_no_other(op):
    """Offsets a minute cannot hold are spelled alike in JSON, though the instants differ."""

    def at(offset: timedelta) -> datetime:
        return WHEN.replace(tzinfo=timezone(offset))

    second, twenty = (op(at(timedelta(seconds=s))) for s in (1, 20))
    assert effect_digest(second) != effect_digest(twenty)
    there = WHEN.astimezone(timezone(timedelta(hours=-7)))
    assert effect_digest(op(there)) == effect_digest(op(WHEN))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            Step("ask", AskLLM([{"role": "user", "content": "a"}], dict)),
            Step("ask", AskLLM([{"role": "user", "content": "b"}], dict)),
        ),
        (
            Step("judge", Judge(state={"x": 1}, questions={}, response_schema=dict)),
            Step("judge", Judge(state={"x": 2}, questions={}, response_schema=dict)),
        ),
    ],
    ids=["ask", "judge"],
)
def test_a_model_request_is_a_digest_that_tells_requests_apart(first, second):
    assert set(effect_of(first)) == {"request", "schema"}
    assert effect_of(first)["request"] != effect_of(second)["request"]


def test_an_effect_is_the_same_under_every_hash_seed():
    probe = (
        "from dataclasses import make_dataclass\n"
        "from effective.domain import CallTool\n"
        "from effective.ops import Step\n"
        "from effective.handlers.base import effect_of\n"
        "tags = {'c', 'a', 'b', 'd'}\n"
        "Held = make_dataclass('Held', [('tags', set[str])])\n"
        "held = Held(tags)\n"
        "from pydantic import BaseModel, ConfigDict, Field, RootModel\n"
        "class Item(BaseModel):\n"
        "    model_config = ConfigDict(frozen=True)\n"
        "    name: str\n"
        "class Box(BaseModel):\n"
        "    model_config = ConfigDict(serialize_by_alias=True)\n"
        "    items: frozenset[Item] = Field(serialization_alias='')\n"
        "box = Box(items=frozenset(Item(name=tag) for tag in tags))\n"
        "Batch = make_dataclass('Batch', [('items', RootModel[frozenset[Item]])])\n"
        "batch = Batch(RootModel[frozenset[Item]](box.items))\n"
        "from pydantic.dataclasses import dataclass as checked\n"
        "@checked\n"
        "class Checked:\n"
        "    tags: set[str]\n"
        "class Renamed(BaseModel):\n"
        "    tags: set[str] = Field(alias='t')\n"
        "class Nested(BaseModel):\n"
        "    root_model: RootModel[set[str]]\n"
        "renamed = make_dataclass('Holder', [('at', Renamed)])(Renamed(t=tags))\n"
        "nested = Nested(root_model=RootModel[set[str]](tags))\n"
        "args = {'tags': tags, 'held': held, 'box': box, 'batch': batch}\n"
        "args |= {'checked': Checked(tags), 'renamed': renamed, 'nested': nested}\n"
        "print(effect_of(Step('t', CallTool('t', dict, args))))\n"
    )
    seen = {
        subprocess.run(
            [sys.executable, "-c", probe],
            env={"PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }
    assert len(seen) == 1, seen


def test_an_op_whose_set_of_models_stands_beside_a_spent_iterator_is_refused():
    class Streamed(BaseModel):
        items: frozenset[_Frozen]
        stream: object

    held = Streamed(items=frozenset({_Frozen(x=1)}), stream=iter([1, 2, 3]))
    with pytest.raises(CompositionRefused):
        CallTool("t", dict, {"held": held})


class _Rows(BaseModel):
    rows: Any


@pytest.mark.parametrize(
    ("args", "said"),
    [
        ({"batch": iter([1])}, "args['batch'] is a list_iterator"),
        ({"batch": [{"rows": map(str, [1])}]}, "args['batch'][0]['rows'] is a map"),
        ({"batch": _Rows(rows=(n for n in [1]))}, "args['batch'].rows is a generator"),
        ({"batch": deque([iter([])])}, "args['batch'][0] is a list_iterator"),
    ],
    ids=["itself", "nested", "in a model", "empty"],
)
def test_a_tool_call_holding_an_iterator_says_where_it_is_and_what_to_pass(args, said):
    with pytest.raises(CompositionRefused) as refused:
        CallTool("pay", dict, {"to": "ann", **args})
    message = str(refused.value)
    assert "the tool call 'pay'" in message
    assert said in message
    assert "pass list(...) of it" in message


def test_a_tool_call_holding_an_open_file_says_to_pass_its_path(tmp_path):
    (tmp_path / "rows.csv").write_text("a")
    with (
        (tmp_path / "rows.csv").open() as held,
        pytest.raises(CompositionRefused, match="pass its path"),
    ):
        CallTool("load", dict, {"rows": held})


def test_a_tool_call_may_hold_what_holds_itself_or_has_no_json():
    """What JSON cannot write is the gate's to refuse, where there is one."""
    batch: list[Any] = [object()]
    batch.append(batch)
    assert CallTool("pay", dict, {"batch": batch}).args["batch"] is batch


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)
    x: int


class _Listing(BaseModel):
    """Serializers that read what they are given, beside a set whose Python dump raises."""

    stream: Any = ()
    order: set[int] = {1, 2}
    masked: Any = None
    items: frozenset[_Frozen] = frozenset({_Frozen(x=1)})

    @field_serializer("stream")
    def listed(self, stream: Any) -> list[Any]:
        return list(stream)

    @field_serializer("order")
    def falling(self, order: set[int]) -> list[int]:
        return sorted(order, reverse=True)

    @field_serializer("masked")
    def hidden(self, masked: Any) -> str:
        return "hidden"


def test_a_field_is_shown_as_its_own_serializer_gives_it():
    held = _Listing(stream=[1], masked={"ref": Key.parse("e1"), "label": "private"})
    op = Step("t", CallTool("t", dict, {"held": held}))
    assert effect_of(op)["args"]["held"] == {
        "stream": [1],
        "order": [2, 1],
        "masked": "hidden",
        "items": [{"x": 1}],
    }


def test_an_iterator_is_refused_before_a_serializer_reads_it():
    held = _Listing(stream=iter([1, 2]))
    with pytest.raises(CompositionRefused, match=r"args\['held'\]\.stream"):
        CallTool("t", dict, {"held": held})
    assert list(held.stream) == [1, 2]


def test_a_ledger_row_holding_an_iterator_is_refused_at_the_gate():
    row = LedgerRow(event_id=Key.parse("e1"), kind="k", rows=iter([1]))
    with pytest.raises(UnshowableEffect, match=r"value\.rows is a list_iterator.*pass list"):
        effect_of(AppendLedgerRow(row))


def test_an_artifact_holding_an_iterator_is_refused_where_it_is_made():
    with pytest.raises(CompositionRefused, match=r"an artifact.*value\['rows'\].*pass list"):
        StoreArtifact({"rows": iter([1, 2])}, "application/json")


class _Recent(deque[Any]):
    label = "kept"


class _Told(BaseModel):
    """Serializers that ask what they were given."""

    ref: Any = Key.parse("e1")
    recent: Any = _Recent([{"b", "a"}], maxlen=3)

    @field_serializer("ref")
    def named(self, ref: Any) -> str:
        return f"{type(ref).__name__} {ref.display()}"

    @field_serializer("recent")
    def bounded(self, recent: Any) -> str:
        return f"{recent.label} {recent.maxlen}"

    @computed_field
    @property
    def given(self) -> list[str]:
        return sorted(self.model_fields_set)


def test_a_serializer_is_given_what_the_op_holds():
    op = Step("t", CallTool("t", dict, {"held": _Told()}))
    assert effect_of(op)["args"]["held"] == {"ref": "Key e1", "recent": "kept 3", "given": []}


@pytest.mark.parametrize("raw", [b"\xff", {1: "a", "1": "b"}], ids=["bytes", "keys alike"])
def test_an_argument_whose_json_would_not_be_what_the_tool_gets_is_refused(raw):
    with pytest.raises(UnshowableEffect, match="batch"):
        effect_of(Step("t", CallTool("t", dict, {"batch": raw})))


def test_a_list_that_holds_itself_is_refused():
    batch: list[Any] = []
    batch.append(batch)
    with pytest.raises(UnshowableEffect, match="batch"):
        effect_of(Step("t", CallTool("t", dict, {"batch": batch})))


def test_a_key_that_no_schema_types_is_written_as_its_text():
    key = compose_key(t"e:{Segment('1')}")
    assert to_jsonable_python({"ref": [key]}) == {"ref": [key.stored()]}


def test_a_field_kept_out_of_the_dump_may_hold_an_iterator():
    class Logged(BaseModel):
        n: int
        log: Any = Field(default=None, exclude=True)

    held = Logged(n=1, log=iter([1]))
    assert effect_of(Step("t", CallTool("t", dict, {"held": held})))["args"] == {"held": {"n": 1}}


@pytest.mark.parametrize("said", [iter([5]), object(), "another effect"])
def test_a_request_shows_the_effect_it_binds_whatever_its_policy_said(said):
    detail = {"effect": said, "terms": "net 30"}
    announced = []
    gate = govern(
        lambda op, state: Park((ApprovalRequest("p", "pay?", detail=detail),)),
        gate="g",
        run_id="r",
        announce=lambda parked, state, effect: announced.append((parked, effect)) or _charge(0),
    )
    gate(_charge(5)).send(None)
    ((parked, bound),) = announced
    (request,) = parked.requests
    assert request.detail == {"effect": effect_of(_charge(5)), "terms": "net 30"}
    assert bound == effect_digest(_charge(5))


def test_a_parked_approval_request_carries_the_effect_of_the_op_it_gates():
    def request_for(op: WorkflowOp) -> Any:
        parks = []
        gate = govern(
            permission.as_policy([permission.rules(lambda op: permission.Escalate())]),
            gate="g",
            run_id="r",
            announce=lambda parked, state, effect: parks.append((parked, effect)) or op,
        )
        gate(op).send(None)
        ((parked, bound),) = parks
        (request,) = parked.requests
        return request.detail, bound

    (small, small_bound), (large, large_bound) = map(request_for, map(_charge, (5, 5_000_000)))
    assert small["op_key"] == large["op_key"]
    assert small["effect"] == {"tool": "charge", "args": {"amount": 5}}
    assert large["effect"] == {"tool": "charge", "args": {"amount": 5_000_000}}
    assert (small_bound, large_bound) == (
        digest_atom(small["effect"]),
        digest_atom(large["effect"]),
    )


def test_equal_ops_give_equal_effects_however_their_keys_were_made():
    composed = GateState(run_id="r1", gate="g", op_key="step;tool:x").park_name
    parsed = Key.parse(composed.stored())
    assert composed == parsed  # composed carries a scope; the parse does not

    def ledgered(key: Key) -> AppendLedgerRow:
        return AppendLedgerRow(LedgerRow(event_id=Key.parse("e1"), kind="k", ref=key))

    assert effect_of(ledgered(composed)) == effect_of(ledgered(parsed))
    assert effect_of(ledgered(composed))["ref"] == composed.stored()


def test_a_row_shows_an_extra_field_named_keys():
    """`dict(model)` calls a `keys` it finds on the model, and an extra field is one."""
    row = LedgerRow(event_id=Key.parse("e1"), kind="k", keys=None, items=[1])
    shown = effect_of(AppendLedgerRow(row))
    assert (shown["keys"], shown["items"]) == (None, [1])


class Item(BaseModel, frozen=True):
    n: int


class Batch(BaseModel):
    items: set[Item]
    note: str = Field(default="kept out", exclude=True)


@dataclass
class Wrapped:
    batch: Batch


BATCH = Batch(items={Item(n=10), Item(n=2)})


@pytest.mark.parametrize(
    ("held", "shown"),
    [
        (BATCH, {"items": [{"n": 10}, {"n": 2}]}),
        (Wrapped(BATCH), {"batch": {"items": [{"n": 10}, {"n": 2}]}}),
        (RootModel[list[int]]([1, 2]), [1, 2]),
        (RootModel[str]("x"), "x"),
        (RootModel[list[Key]]([Key.parse("e1")]), ["e1"]),
        (RootModel[Any](Key.parse("e1")), "e1"),
        (RootModel[set[Item]]({Item(n=2)}), [{"n": 2}]),
    ],
    ids=["models", "in a dataclass", "list", "scalar", "key", "untyped key", "set"],
)
def test_a_model_is_shown_whatever_its_dump_is(held, shown):
    """A model's Python dump raises for a set of models, whose dumps do not hash, and a root
    model's is no mapping."""
    op = Step("t", CallTool("t", dict, {"held": held}))
    assert effect_of(op)["args"]["held"] == shown


def test_a_retry_tells_apart_two_rows_that_have_a_field_named_keys():
    """A row holding a type has no encoding, so it is witnessed by its fields."""
    held_int, held_str = (
        LedgerRow(event_id=Key.parse("e1"), kind="k", keys=None, held=held) for held in (int, str)
    )
    assert witness(held_int) == witness(held_int) != witness(held_str)


def test_an_op_with_no_canonical_effect_is_refused_by_name():
    with pytest.raises(UnshowableEffect, match=r"handle.*object"):
        effect_of(Step("t", CallTool("t", dict, {"handle": object()})))


@dataclass(frozen=True)
class _Charges:
    amounts: Iterable[int]


@pytest.mark.parametrize(
    "held",
    [lambda once: once, lambda once: [once], lambda once: deque([once]), _Charges],
    ids=["itself", "in a list", "in a deque", "in a dataclass"],
)
def test_a_tool_call_holding_an_iterator_is_refused_whatever_holds_it(held):
    """A retry would send the tool nothing, with or without a gate."""
    with pytest.raises(CompositionRefused):
        CallTool("t", dict, {"amounts": held(iter([5]))})


def test_a_value_that_is_no_number_shows_the_same_at_each_reading():
    assert effect_digest(_charge(float("nan"))) == effect_digest(_charge(float("nan")))


def _ask(schema: Any) -> Step:
    return Step("ask", AskLLM([], schema))


ONE = create_model("Answer", __module__="one", value=(int, ...))
TWO = create_model("Answer", __module__="two", value=(str, ...))

SPELLED = {
    "a builtin class": (dict, "dict"),
    "a class": (ONE, "one.Answer"),
    "a generic": (GenericAlias(list, (ONE,)), "list[one.Answer]"),
}
"""A response schema, and how its op's effect spells it."""


@pytest.mark.parametrize(("schema", "spelled"), SPELLED.values(), ids=SPELLED.keys())
def test_an_effect_spells_a_response_schema_as_repr_does_inside_a_generic(schema, spelled):
    assert effect_of(_ask(schema))["schema"] == spelled


@pytest.mark.parametrize(
    ("first", "second"), [(list[int], list[str]), (ONE, TWO)], ids=["generics", "two-modules"]
)
def test_two_schemas_that_parse_apart_bind_apart(first, second):
    """A decision bound to the request for one names another effect than a request for the other,
    so it cannot settle it. `ONE` and `TWO` share a name and differ in module and field type."""
    assert effect_digest(_ask(first)) != effect_digest(_ask(second))


class _Guarded(BaseModel):
    shown: int
    secret: str = Field(exclude=True)


@pytest.mark.parametrize(
    ("args", "effect"),
    [
        ({"pairs": {("b", 2), ("a", 1)}}, {"pairs": [["a", 1], ["b", 2]]}),
        ({"models": frozenset({_Frozen(x=2), _Frozen(x=1)})}, {"models": [{"x": 1}, {"x": 2}]}),
        ({"model": _Guarded(shown=1, secret="pw")}, {"model": {"shown": 1}}),
        ({"keys": {Key.parse("tool:b"), Key.parse("tool:a")}}, {"keys": ["tool:a", "tool:b"]}),
    ],
    ids=["set-of-tuples", "frozenset-of-frozen-models", "excluded-field", "set-of-keys"],
)
def test_an_effect_canonicalizes_what_an_argument_holds(args, effect):
    assert effect_of(Step("t", CallTool("t", dict, args))) == {"tool": "t", "args": effect}


class _Masked(BaseModel):
    """Its set of models has no Python dump, and one field is shown as its serializer says."""

    items: frozenset[_Frozen]
    account: str

    @field_serializer("account")
    def last_four(self, account: str) -> str:
        return account[-4:]


def test_a_model_holding_a_set_of_models_keeps_its_fields_serializers():
    masked = _Masked(items=frozenset({_Frozen(x=2), _Frozen(x=1)}), account="99991234")
    shown = effect_of(Step("t", CallTool("t", dict, {"masked": masked})))["args"]["masked"]
    assert shown == {"items": [{"x": 1}, {"x": 2}], "account": "1234"}


def test_an_op_holding_a_set_of_tuples_parks_at_its_gate(sqlite_app):
    app = sqlite_app(":memory:")

    class _Tags:
        def run(self, op):
            return {}

    def tagging():
        return (yield from call_tool("tag", {"pairs": {("a", 1)}}, dict))

    @app.register_task("tag")
    def task(params, ctx):
        policy = permission.as_policy([permission.rules(lambda op: permission.Escalate())])
        gate = govern(policy, gate="g", run_id="r")
        return DurableHandler(ctx, _Tags(), op_layers=(gate,)).run(tagging)

    assert app.run_until_result(app.spawn("tag", {})).state == "waiting"


def test_an_ask_names_its_route_and_an_unrouted_ask_names_none():
    unrouted = Step("ask", AskLLM([{"role": "user", "content": "a"}], dict))
    routed = Step("ask", AskLLM([{"role": "user", "content": "a"}], dict, model="reconciler"))
    assert "model" not in effect_of(unrouted)
    assert effect_of(routed) == {**effect_of(unrouted), "model": "reconciler"}


def test_a_result_gives_its_keys_in_one_order_before_and_after_a_resume(backend):
    """The run parks after it reads the result, so the resumed attempt reads it from the store."""
    token = f"keys-{uuid4().hex[:8]}"
    event, read = compose_key(t"ready:{Segment(token)}"), []

    class Tools:
        def run(self, op):
            return {"total": 1, "id": 2, "b": {"zz": 1, "a": 2}}

    def program(run_id):
        found = yield from call_tool("look", {}, dict)
        read.append((list(found), list(found["b"])))
        yield from await_event(event, dict)
        return None

    backend.register(token, program, Tools(), Fault(), ())
    task_id = backend.spawn(token, token)
    assert backend.run_until_result(task_id).state == "waiting"
    backend.engine.emit_event(event, {})
    assert backend.run_until_result(task_id).state == "completed"
    first, *resumed = read
    assert resumed
    assert resumed == [first] * len(resumed)


class Bill(BaseModel):
    amount: Decimal


def _billed(_run_id, _amount):
    bill = yield from call_tool("bill", {}, dict)
    return bill["amount"]


def _billed_as_decimal(_run_id, _amount):
    bill = yield from call_tool("bill", {}, Bill)
    return bill.amount


def _claimed(run_id, amount):
    row = LedgerRow(event_id=compose_key(t"bill:{Segment(run_id)}"), kind="bill", amount=amount)
    held = yield from claim_ledger(row)
    return held["amount"]


@pytest.mark.parametrize("owed", [_billed, _billed_as_decimal, _claimed])
@pytest.mark.parametrize("amount", [-0.0, 1e16, 1.25], ids=str)
def test_an_approval_of_a_recorded_number_holds_when_the_run_resumes(backend, owed, amount):
    """The store reads `-0.0` back as `0.0`, and `1e16` as an integer, which a `Decimal` field
    spells otherwise too."""
    token = f"pay-{uuid4().hex[:8]}"
    held, paid = [], []

    class Tools:
        def run(self, op):
            match op:
                case CallTool(name="pay", args=args):
                    paid.append(args["amount"])
                    return "paid"
                case _:
                    return {"amount": amount}

    def program(run_id):
        due = yield from owed(run_id, amount)
        return (yield from call_tool("pay", {"amount": due}, str))

    def pays(op):
        match op:
            case Step(op=CallTool(name="pay")):
                held.append(op)
                return permission.Escalate()
            case _:
                return permission.Allow()

    gate = govern(permission.as_policy([permission.rules(pays)]), gate="g", run_id=token)
    backend.register(token, program, Tools(), Fault(), (gate,))
    task_id = backend.spawn(token, token)
    backend.run_until_result(task_id)
    (parked,) = backend.parked(task_id)
    approved = {"answers": {"permission": settling(held[0])}}
    answer(backend.engine, parked, approved, by=Segment("ann"))
    snapshot = backend.run_until_result(task_id)
    assert (snapshot.state, paid) == ("completed", [amount]), snapshot
