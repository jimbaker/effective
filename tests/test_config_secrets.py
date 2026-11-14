"""A credential named by a config and resolved in a handler reaches no recorded or logged surface,
and a replay resolves none. Each test runs a canary credential through one surface and looks for
it in everything that surface writes."""

import copy
import io
import json
import pickle
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict
from pydantic_core import PydanticSerializationError

from effective.api import Effect, append_ledger, ask_llm, step
from effective.config.secrets import Credentials, Secret, SecretRecorded, SecretRef, held
from effective.contexts import RecordingCtx, ReplayCtx
from effective.domain import AskLLM, CallTool, DomainOp, Judge
from effective.engines.sqlite import SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.keys import Name, compose_key
from effective.layers import compose_domain
from effective.ops import LedgerRow
from effective.telemetry import log_sink, otlp_jsonl_sink, traced

CANARY = "canary-7f3e9b"
REF = SecretRef(scope="firm", name="ledger", purpose="erp")
ROW = compose_key(t"posting:{Name('p1')}")


def vault(ref: SecretRef) -> Secret:
    """A provider holding the one canary credential."""
    return Secret(ref, CANARY)


def locked(ref: SecretRef) -> Secret:
    """A provider a replay must never ask."""
    raise AssertionError(f"a replay asked for {ref.name}")


class AuthFailed(Exception):
    """The service's refusal, sanitized: an operation and a fault code, never the server's text."""


class Books:
    """The outside service: it checks the credential it is sent."""

    def __init__(self) -> None:
        self.posted: list[int] = []

    def post(self, password: str, amount: int) -> dict[str, Any]:
        if password != CANARY:
            raise AuthFailed("post: AUTH_FAILED")
        self.posted.append(amount)
        return {"posted": amount}


class Adapter:
    """A credentialed adapter: it resolves its credential inside the call, for that attempt, and
    sends the revealed string only to the service."""

    def __init__(self, credentials: Credentials, books: Books) -> None:
        self.credentials, self.books = credentials, books

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case CallTool(name="post", args={"ref": ref, "amount": amount}):
                secret = self.credentials(SecretRef.model_validate(ref))
                return self.books.post(secret.reveal(), amount)
            case CallTool(name="leak_result"):
                return self.credentials(REF)
            case CallTool(name="leak_error"):
                raise RuntimeError(self.credentials(REF))
            case _:
                return "answered"


def post(amount: int) -> Effect[dict[str, Any]]:
    args = {"ref": REF.model_dump(), "amount": amount}
    yield from append_ledger(LedgerRow(event_id=ROW, kind="posting", ref=REF.model_dump()))
    return (yield from step("post", CallTool(name="post", args=args, result_schema=dict)))


def test_a_run_sends_the_credential_to_the_service_and_records_none_of_it(tmp_path, sqlite_app):
    db = tmp_path / "run.db"
    app, books, log, spans = sqlite_app(str(db)), Books(), io.StringIO(), tmp_path / "spans.jsonl"

    @app.register_task("post")
    def task(params: dict[str, Any], ctx: Any) -> Any:
        ledger = SqliteLedger(app.conn, params["run_id"], app.write_lock)
        sinks = [traced(log_sink(log, min_level="debug")), traced(otlp_jsonl_sink(spans))]
        world = compose_domain(sinks, Adapter(vault, books))
        return DurableHandler(ctx, world, ledger=ledger).run(lambda: post(30))

    done = app.run_until_result(app.spawn("post", {"run_id": "r1"}))
    assert done is not None
    assert (done.state, done.result, books.posted) == ("completed", {"posted": 30}, [30])
    app.close()
    written = b"".join(path.read_bytes() for path in tmp_path.iterdir())
    assert CANARY.encode() not in written
    assert CANARY not in log.getvalue()


def test_a_replay_resolves_no_credential():
    ctx, books = RecordingCtx(), Books()
    live = DurableHandler(ctx, Adapter(vault, books)).run(lambda: post(30))
    replayed = DurableHandler(ReplayCtx(ctx.log), Adapter(locked, Books())).run(lambda: post(30))
    assert replayed == live == {"posted": 30}
    assert books.posted == [30]
    assert CANARY not in repr(ctx.log)


def test_a_wrong_credential_is_a_sanitized_refusal():
    def wrong(ref: SecretRef) -> Secret:
        return Secret(ref, "not-it")

    with pytest.raises(AuthFailed, match="AUTH_FAILED") as refused:
        DurableHandler(RecordingCtx(), Adapter(wrong, Books())).run(lambda: post(30))
    assert "not-it" not in str(refused.value)


def leaked(name: str) -> Effect[Any]:
    return (yield from step(name, CallTool(name=name, result_schema=object)))


def secret_in_args() -> Effect[Any]:
    op = CallTool(name="post", args={"secret": vault(REF)}, result_schema=dict)
    return (yield from step("post", op))


def secret_in_prompt() -> Effect[Any]:
    return (yield from ask_llm("ask", [{"role": "user", "content": vault(REF)}], str))


def secret_in_ledger() -> Effect[Any]:
    yield from append_ledger(LedgerRow(event_id=ROW, kind="posting", secret=vault(REF)))


@pytest.mark.parametrize(
    "workflow",
    [lambda: leaked("leak_result"), secret_in_args, secret_in_prompt, secret_in_ledger],
    ids=["a result", "an op's arguments", "a model prompt", "a ledger row"],
)
def test_a_secret_on_its_way_to_a_durable_surface_fails_the_write(workflow, tmp_path, sqlite_app):
    db = tmp_path / "run.db"
    app = sqlite_app(str(db))

    @app.register_task("leak")
    def task(params: dict[str, Any], ctx: Any) -> Any:
        ledger = SqliteLedger(app.conn, params["run_id"], app.write_lock)
        return DurableHandler(ctx, Adapter(vault, Books()), ledger=ledger).run(workflow)

    done = app.run_until_result(app.spawn("leak", {"run_id": "r1"}, max_attempts=1))
    assert done is not None
    assert done.state == "failed"
    app.close()
    assert CANARY.encode() not in b"".join(path.read_bytes() for path in tmp_path.iterdir())


def test_an_exception_holding_a_secret_records_its_reference(tmp_path, sqlite_app):
    app = sqlite_app(str(tmp_path / "run.db"))

    @app.register_task("leak")
    def task(params: dict[str, Any], ctx: Any) -> Any:
        return DurableHandler(ctx, Adapter(vault, Books())).run(lambda: leaked("leak_error"))

    done = app.run_until_result(app.spawn("leak", {"run_id": "r1"}, max_attempts=1))
    assert done is not None
    assert done.state == "failed"
    assert "Secret(firm/ledger)" in repr(done.failure)
    app.close()
    assert CANARY.encode() not in b"".join(path.read_bytes() for path in tmp_path.iterdir())


@dataclass(frozen=True)
class Boxed:
    inside: Any


class Opaque:
    """An object `held` does not open: what it holds is the caller's to keep apart."""

    def __init__(self, inside: Any) -> None:
        self.inside = inside


class Holder(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    secret: Secret


@pytest.mark.parametrize(
    "write",
    [
        lambda secret: pickle.dumps(secret),
        lambda secret: pickle.dumps({"held": [secret]}),
        lambda secret: Holder(secret=secret).model_dump(),
        lambda secret: Holder(secret=secret).model_dump_json(),
    ],
    ids=["pickle", "pickle, nested", "a model's dump", "a model's JSON"],
)
def test_a_secret_refuses_to_be_recorded(write):
    with pytest.raises((SecretRecorded, PydanticSerializationError)) as refused:
        write(vault(REF))
    assert CANARY not in str(refused.value)


@pytest.mark.parametrize(
    "read",
    [repr, str, lambda s: f"{s}", lambda s: f"{s:>40}", lambda s: json.dumps([s], default=str)],
    ids=["repr", "str", "format", "format with a spec", "json, default=str"],
)
def test_a_secret_reads_as_its_reference(read):
    assert read(vault(REF)).strip(' "[]') == "Secret(firm/ledger)"


def test_a_secret_is_its_own_copy_and_cannot_be_changed():
    secret = vault(REF)
    assert copy.copy(secret) is secret
    assert copy.deepcopy({"s": secret})["s"] is secret
    with pytest.raises(AttributeError):
        secret.ref = REF
    assert not hasattr(secret, "__dict__")
    assert secret.reveal() == CANARY


def test_a_secret_is_not_a_config_value():
    from effective.config.combinator import Mistyped, given

    with pytest.raises(Mistyped):
        given("password", vault(REF))  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    "build",
    [
        lambda: AskLLM(messages=[{"role": "user", "content": vault(REF)}], response_schema=str),
        lambda: AskLLM(messages=t"post with {vault(REF)}", response_schema=str),
        lambda: Judge(
            state={"login": {"password": vault(REF)}}, questions={}, response_schema=dict
        ),
        lambda: Judge(state={}, questions={"q": vault(REF)}, response_schema=dict),  # ty: ignore[invalid-argument-type]
        lambda: AskLLM(messages=[], response_schema=str, answer_schema={"default": vault(REF)}),
    ],
    ids=[
        "a message",
        "a template's hole",
        "a judgment's state",
        "a judgment's question",
        "a schema",
    ],
)
def test_a_model_call_refuses_a_secret_in_its_prompt(build):
    with pytest.raises(SecretRecorded, match="a model prompt"):
        build()


@pytest.mark.parametrize(
    ("value", "found"),
    [
        ({"a": [1, ("x", {vault(REF)})]}, True),
        (LedgerRow(event_id=ROW, kind="k", secret=vault(REF)), True),
        (Holder.model_construct(secret=vault(REF)), True),
        ({vault(REF): 1}, True),
        (Boxed(vault(REF)), True),
        (frozenset({vault(REF)}), True),
        ({"a": [1, "x", REF]}, False),
        (Opaque(vault(REF)), False),
    ],
    ids=[
        "nested",
        "a model's extra",
        "a model's field",
        "a key",
        "a dataclass",
        "a frozenset",
        "a reference only",
        "an opaque holder",
    ],
)
def test_held_finds_a_secret_wherever_it_sits(value, found):
    assert (held(value) is not None) == found


def test_held_visits_a_cycle_and_a_shared_part_once():
    looped: list[Any] = []
    looped.append(looped)
    assert held(looped) is None
    shared: Any = []
    for _ in range(64):
        shared = [shared, shared]
    assert held([shared, vault(REF)]) is not None


def test_an_event_holding_a_secret_is_refused(tmp_path, sqlite_app):
    app = sqlite_app(str(tmp_path / "run.db"))
    with pytest.raises(PydanticSerializationError):
        app.emit_event("approved", {"by": vault(REF)})
    app.close()
    assert CANARY.encode() not in b"".join(path.read_bytes() for path in tmp_path.iterdir())


def test_the_cache_keeps_no_result_holding_a_secret():
    from effective import Usage
    from effective.cache import _entry

    assert _entry(object, {"login": vault(REF)}, Usage()) is None
