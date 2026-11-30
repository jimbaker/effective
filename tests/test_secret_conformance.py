"""Conformance: `effective.config.secrets`, the serializers and a durable run against the Lean
model's rows.

`formal/lean/Effective/Secrets.lean` proves that a run records no credential atom, given that
no value it holds is a revealed string, and that a run whose calls are on the tape asks the
provider for nothing. `formal/lean/SecretVectors.lean` evaluates the model into
`formal/secret_vectors.json`; `just formal-vectors-check` shows the file is what the model emits
now. Two kinds of row:

- a value written to one surface: what the surface writes, as atoms (numbers, references), or
  the refusal;
- a run of credentialed calls and writes over a tape a first run recorded: the references the
  provider was asked for, whether the run failed, and what each entry of the record holds.

A reference `r` is `SecretRef(scope="s", name=str(r), purpose="p")`, its credential the canary
`canary-{1000 + r}`, and the service answers an even reference with the number and an odd one
with the `Secret` itself. Every row also checks that no canary appears anywhere the run wrote.

A tool span over a pydantic model holding a `Secret` refuses to be built, where the model, which
has no models, shows the secret's reference (`spans_refuse`). The model's theorems hold whichever
of a value's references a refusal names, and a row lists them all. The Python's refusal names one
or none: `to_jsonable_python` refuses a `Secret` as an unknown type without naming it, and `held`
names the secret its walk meets first. A row checks that a named reference is one it lists.
"""

import io
import json
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict
from pydantic_core import PydanticSerializationError

from effective import Usage
from effective.api import Effect, append_ledger, ask_llm, step
from effective.cache import _entry
from effective.config.secrets import Secret, SecretRecorded, SecretRef
from effective.contexts import RecordingCtx, ResumeCtx
from effective.domain import AskLLM, CallTool, DomainOp, Judge
from effective.engines.sqlite import SqliteApp
from effective.handlers.durable import DurableHandler
from effective.keys import Index, Name, compose_key
from effective.layers import compose_domain
from effective.ops import LedgerRow
from effective.telemetry import _as_text, log_sink, traced

pytestmark = pytest.mark.conformance

_VECTORS_PATH = Path(__file__).resolve().parents[1] / "formal" / "secret_vectors.json"
VECTORS: list[dict[str, Any]] = json.loads(_VECTORS_PATH.read_text())
SURFACES = [row for row in VECTORS if "surface" in row]
RUNS = [row for row in VECTORS if "program" in row]


type Shape = int | SecretRef | list[Shape]
"""The schema a row's value has, so the cache reads a kept value back exactly."""


def ref(r: int) -> SecretRef:
    return SecretRef(scope="s", name=str(r), purpose="p")


def canary(cred: int) -> str:
    return f"canary-{cred}"


@dataclass(frozen=True)
class Boxed:
    """A pair as a dataclass."""

    a: Any
    b: Any


class Paired(BaseModel):
    """A pair as a pydantic model."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    a: Any
    b: Any


PAIRS = {
    "list": lambda a, b: [a, b],
    "tuple": lambda a, b: (a, b),
    "dict": lambda a, b: {"a": a, "b": b},
    "dataclass": Boxed,
    "model": lambda a, b: Paired(a=a, b=b),
}
"""The Python containers a model pair stands for: each row runs through every one."""


def value(raw: Mapping[str, Any], shape: str = "list") -> Any:
    """The Python value a row's value stands for, its pairs built as `shape`."""
    match raw:
        case {"nat": n}:
            return n
        case {"ref": r}:
            return ref(r)
        case {"secret": r, "cred": cred}:
            return Secret(ref(r), canary(cred))
        case {"pair": [a, b]}:
            return PAIRS[shape](value(a, shape), value(b, shape))
        case _:
            raise ValueError(raw)


def canaries(raw: Any) -> set[str]:
    """Every canary a row's value holds."""
    match raw:
        case {"cred": cred}:
            return {canary(cred)}
        case {"pair": [a, b]}:
            return canaries(a) | canaries(b)
        case {"lit": v}:
            return canaries(v)
        case dict():
            return set().union(*map(canaries, raw.values()))
        case list():
            return set().union(*map(canaries, raw))
        case _:
            return set()


def held_refs(raw: Any) -> set[str]:
    """The reference of every secret a row's value, or a program's literals, hold."""
    match raw:
        case {"secret": r}:
            return {str(r)}
        case dict():
            return set().union(*map(held_refs, raw.values()))
        case list():
            return set().union(*map(held_refs, raw))
        case _:
            return set()


def atoms(written: Any) -> list[dict[str, int]]:
    """A serialized value's atoms: a number, a reference's dump, or a pair of them."""
    match written:
        case bool():
            raise TypeError(written)
        case int():
            return [{"nat": written}]
        case {"scope": "s", "name": name, "purpose": "p"}:
            return [{"ref": int(name)}]
        case {"a": a, "b": b}:
            return atoms(a) + atoms(b)
        case list():
            return [atom for item in written for atom in atoms(item)]
        case _:
            raise TypeError(written)


def shows(text: str, expected: list[dict[str, int]]) -> bool:
    """Whether displayed text carries each atom: a number as digits, a reference as its name."""
    for atom in expected:
        match atom:
            case {"nat": n} if str(n) not in text:
                return False
            case {"ref": r} if f"Secret(s/{r})" not in text and f"name='{r}'" not in text:
                return False
            case {"cred": _}:
                return False
    return True


def refusal_names(refused: BaseException, names: set[str]) -> bool:
    """Whether a refusal names no reference, or one of `names`."""
    if isinstance(refused, SecretRecorded):
        named = refused.ref.name
        return named in names and f"s/{named}" in str(refused)
    return isinstance(refused, PydanticSerializationError)


class Answering:
    """A world answering any tool with the value it was built with, and recording prompts."""

    def __init__(self, answer: Any = None, raised: Any = None) -> None:
        self.answer, self.raised, self.prompts = answer, raised, []

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case AskLLM(messages=messages):
                self.prompts.append(messages)
                return "answered"
            case _ if self.raised is not None:
                raise RuntimeError(self.raised)
            case _:
                return self.answer


ROW = compose_key(t"w:{Name('row')}")


def returned(v: Any) -> Effect[Any]:
    return (yield from step("t", CallTool(name="t", result_schema=object)))


def checkpointed(v: Any) -> tuple[Any, str]:
    ctx = RecordingCtx()
    DurableHandler(ctx, Answering(v)).run(lambda: returned(v))
    [governed, kept] = ctx.log.values()
    assert governed is None  # the run's governance record: none
    return atoms(kept), repr(ctx.log)


def ledgered(v: Any) -> tuple[Any, str]:
    def ledger() -> Effect[None]:
        yield from append_ledger(LedgerRow(event_id=ROW, kind="w", v=v))

    ctx = RecordingCtx()
    DurableHandler(ctx, Answering()).run(ledger)
    [governed, row] = ctx.log.values()
    assert governed is None  # the run's governance record: none
    return atoms(row["v"]), repr(ctx.log)


def resulted(v: Any) -> tuple[Any, str]:
    done = DurableHandler(RecordingCtx(), Answering()).run(lambda: returned_none(v))
    return atoms(done), repr(done)


def emitted(v: Any) -> tuple[Any, str]:
    with closing(SqliteApp(":memory:")) as app:
        app.emit_event("approved", {"v": v})
        [(payload,)] = app.conn.execute("SELECT payload FROM events").fetchall()
    return atoms(found_v(json.loads(payload))), payload


def found_v(payload: Any) -> Any:
    """The value emitted under `v`, wherever the engine's wire form puts it."""
    match payload:
        case {"v": v}:
            return v
        case dict():
            return next(found_v(item) for item in payload.values() if has_v(item))
        case _:
            raise LookupError(payload)


def has_v(payload: Any) -> bool:
    return isinstance(payload, dict) and ("v" in payload or any(map(has_v, payload.values())))


def cached(v: Any) -> tuple[Any, str]:
    entry = _entry(Shape, v, Usage())
    if entry is None:
        raise PydanticSerializationError("not kept")
    return atoms(json.loads(entry)["result"]), entry.decode()


def failed(v: Any) -> tuple[Any, str]:
    ctx = RecordingCtx()
    with pytest.raises(RuntimeError) as raised:
        DurableHandler(ctx, Answering(raised=v)).run(lambda: returned(v))
    return repr(raised.value), f"{raised.value!r} {raised.value} {ctx.log!r}"


def logged(v: Any) -> tuple[Any, str]:
    """A tool span over `v`, as its arguments and its result, through both sinks. A span keeps
    neither at this level, so what it shows is the masked text `default=str` gives; a pydantic
    model holding a `Secret` refuses to be dumped into the span."""
    log, spans = io.StringIO(), []
    sinks = [traced(log_sink(log, min_level="debug")), traced(spans.append)]
    world = compose_domain(sinks, Answering(v))
    world.run(CallTool(name="t", args={"v": v}, result_schema=object))
    text = f"{log.getvalue()} {[json.dumps(vars(span), default=str) for span in spans]}"
    return _as_text(v), text


PROMPTS = {
    "messages": lambda v: AskLLM(messages=v, response_schema=str),
    "template": lambda v: AskLLM(messages=t"{v}", response_schema=str),
    "schema": lambda v: AskLLM(messages=[], response_schema=str, answer_schema={"v": v}),
    "state": lambda v: Judge(state={"v": v}, questions={}, response_schema=dict),
    "question": lambda v: Judge(state={}, questions={"q": v}, response_schema=dict),
}
"""Where a value can sit in a model call's prompt: each prompt row runs through every one."""


def prompted(v: Any, where: str = "messages") -> tuple[Any, str]:
    op = PROMPTS[where](v)
    return _as_text(v), repr(op)


WRITE = {
    "checkpoint": checkpointed,
    "ledger": ledgered,
    "result": resulted,
    "event": emitted,
    "cache": cached,
    "failure": failed,
    "telemetry": logged,
    "prompt": prompted,
}
"""Each surface: what it wrote for a value, as atoms or text, and every text it left."""


def write(surface: str, v: Any) -> tuple[Any, str]:
    return WRITE[surface](v)


def returned_none(v: Any) -> Effect[Any]:
    yield from ()
    return v


DISPLAYED = {"failure", "telemetry", "prompt"}


def spans_refuse(row: Mapping[str, Any], shape: str) -> bool:
    """Where the Python refuses what the model displays: a tool span dumps a pydantic model with
    `model_dump(mode="json")`, which refuses a `Secret` inside it. Both keep the credential out;
    the model shows the reference, the Python fails the span."""
    pair = "pair" in row["value"]
    return (
        row["surface"] == "telemetry"
        and shape == "model"
        and pair
        and bool(held_refs(row["value"]))
    )


def named(row: Mapping[str, Any]) -> set[str]:
    """The references a row's refusal may name: those the model lists, or, where the model displays
    what the Python refuses or the cache drops, those the value holds."""
    listed = {str(atom["ref"]) for atom in row.get("refused", ())}
    return listed or held_refs(row["value"])


@pytest.mark.parametrize("shape", PAIRS)
@pytest.mark.parametrize("row", SURFACES, ids=lambda row: f"{row['surface']}:{row['value']}")
def test_a_surface_writes_what_the_model_says(row, shape):
    if row["surface"] == "cache" and shape != "list":
        pytest.skip("the cache keeps a value its schema, `Shape`, reads back exactly: lists only")
    v, secrets = value(row["value"], shape), canaries(row["value"])
    wheres = PROMPTS if row["surface"] == "prompt" else [None]
    for where in wheres:
        written_to = partial(prompted, where=where) if where else WRITE[row["surface"]]
        if "refused" in row or spans_refuse(row, shape):
            with pytest.raises((SecretRecorded, PydanticSerializationError)) as refused:
                written_to(v)
            assert refusal_names(refused.value, named(row))
            assert not any(c in f"{refused.value} {refused.value.args}" for c in secrets)
            continue
        written, left = written_to(v)
        if row["surface"] in DISPLAYED:
            assert shows(written, row["written"])
        else:
            assert written == row["written"]
        assert not any(c in left for c in secrets)


class Adapter:
    """The credentialed adapter of the rows: it resolves the reference in the call, sends the
    revealed canary to the service, and answers with the number or the `Secret`."""

    def __init__(self) -> None:
        self.asked: list[int] = []
        self.prompts: list[Any] = []

    def credentials(self, r: SecretRef) -> Secret:
        self.asked.append(int(r.name))
        return Secret(r, canary(1000 + int(r.name)))

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case CallTool(name="post", args={"ref": raw}):
                secret = self.credentials(SecretRef.model_validate(raw))
                r = int(secret.ref.name)
                if r % 2 == 1:
                    return secret
                assert secret.reveal() == canary(1000 + r)
                return r
            case AskLLM(messages=messages):
                self.prompts.append(messages)
                return "answered"
            case _:
                raise AssertionError(op)


def expr(raw: Mapping[str, Any], results: Mapping[int, Any]) -> Any:
    match raw:
        case {"lit": v}:
            return value(v)
        case {"result": n}:
            return results.get(n, 0)
        case {"pair": [a, b]}:
            return [expr(a, results), expr(b, results)]
        case _:
            raise ValueError(raw)


def program(instrs: list[Mapping[str, Any]], ctx: ResumeCtx, adapter: Adapter, seen: list[Any]):
    """The row's program as a workflow. Each live call and each write appends what it recorded,
    in the model's terms, to `seen`, as it happens, so a refusal stops the record where it stops
    the run."""

    def ran() -> Any:
        return ctx.log[ctx.ran[-1]]

    def workflow() -> Effect[None]:
        results: dict[int, Any] = {}
        for i, instr in enumerate(instrs):
            match instr:
                case {"call": n, "ref": r}:
                    before = len(ctx.ran)
                    args = {"ref": ref(r).model_dump()}
                    call = CallTool(name="post", args=args, result_schema=object)
                    results[n] = yield from step(compose_key(t"call:{Index(n)}"), call)
                    if len(ctx.ran) > before:
                        seen.append(atoms(ran()))
                case {"write": "ledger", "expr": e}:
                    key = compose_key(t"w:{Index(i)}")
                    yield from append_ledger(LedgerRow(event_id=key, kind="w", v=expr(e, results)))
                    seen.append(atoms(ran()["v"]))
                case {"write": "prompt", "expr": e}:
                    yield from ask_llm(compose_key(t"ask:{Index(i)}"), expr(e, results), str)
                    seen.append(atoms(_dumped(adapter.prompts[-1])))
                case {"write": "cache", "expr": e}:
                    if (entry := _entry(Shape, expr(e, results), Usage())) is not None:
                        seen.append(atoms(json.loads(entry)["result"]))
                case _:
                    raise ValueError(instr)

    return workflow


@pytest.mark.parametrize("row", RUNS, ids=lambda row: json.dumps(row["program"]))
def test_a_run_over_a_tape_asks_and_records_what_the_model_says(row):
    names = [instr["call"] for instr in row["program"] if "call" in instr]
    assert len(names) == len(set(names)), "a call is on the tape by its name: name each once"
    assert all("call" in instr for instr in row["tape"]), "the tape holds calls; writes are live"
    first = ResumeCtx({})
    DurableHandler(first, Adapter()).run(program(row["tape"], first, Adapter(), []))
    ctx, adapter, seen = ResumeCtx(first.log), Adapter(), []
    run = program(row["program"], ctx, adapter, seen)
    refused = attempt(lambda: DurableHandler(ctx, adapter).run(run))
    failed, text = refused is not None, f"{refused} {getattr(refused, 'args', ())}"
    assert refused is None or refusal_names(refused, held_refs(row["program"]))
    assert (adapter.asked, failed) == (row["asked"], row["failed"])
    secrets = canaries(row["program"]) | {canary(1000 + r) for r in range(16)}
    assert not any(c in f"{text} {ctx.log!r} {first.log!r}" for c in secrets)
    assert seen == expected(row)


def attempt(run: Any) -> BaseException | None:
    """The refusal a run raised, or `None` when it finished."""
    try:
        run()
    except (SecretRecorded, PydanticSerializationError) as refused:
        return refused
    return None


def expected(row: Mapping[str, Any]) -> list[Any]:
    """The model's record, the entry a failure adds left out: the Python raises it instead."""
    log = row["log"]
    return log[:-1] if row["failed"] else log


def _dumped(v: Any) -> Any:
    from pydantic_core import to_jsonable_python

    return to_jsonable_python(v)
