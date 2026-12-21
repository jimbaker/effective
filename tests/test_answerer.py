"""Who answered each model call: the answerer an interpreter was given names itself, and the
checkpoint records it beside the call's result and usage, so an audit can read it."""

from typing import Any

import pytest
from pydantic import BaseModel

from effective.api import ask_llm, judge
from effective.cache import Cache, FileStore
from effective.checkpoints import read_sqlite_task
from effective.cost import MeteredInterpreter, Usage, answerer
from effective.domain import AskLLM, CallTool, ChoiceAnswer, Identity
from effective.engines.sqlite import SqliteApp, SqliteTaskContext
from effective.handlers.durable import DurableHandler
from effective.judgment import Choice
from effective.telemetry import genai_attributes, traced

READER = Identity(provider="openai", model="gpt-6-luna")
RECONCILER = Identity(provider="anthropic", model="claude-opus-5-5")
JUDGE = Identity(provider="gemini", model="g-1")
KIND = Choice({"guest": None, "delivery": None})
USED = Usage(prompt_tokens=10, cost=0.001)


class Kind(BaseModel):
    KIND: ChoiceAnswer


def replying(text: str):
    def call(op: AskLLM[Any]) -> tuple[Any, Usage]:
        return text, USED

    return call


def judging(op: Any) -> tuple[Any, Usage]:
    return {"KIND": {"choice": "guest", "confidence": 0.9, "probabilities": {"guest": 0.9}}}, USED


def unasked(op: Any) -> Any:
    raise AssertionError("a replay asks no one")


def asking():
    read = yield from ask_llm("read", "what is it?", str)
    settled = yield from ask_llm("settle", "and then?", str, model="reconciler")
    kind = yield from judge("kind", t"Which? {KIND}", Kind)
    return [read, settled, kind.KIND.choice]


@pytest.fixture
def app(tmp_path):
    made = SqliteApp(str(tmp_path / "store.db"))
    yield made
    made.close()


def ran(app: SqliteApp, task: Any, interpreter: MeteredInterpreter) -> Any:
    ctx = SqliteTaskContext(app.conn, task, clock=app.clock)
    return DurableHandler(ctx, interpreter).run(asking)


def recorded(tmp_path, task: Any) -> dict[str, Any]:
    """Each model call's recorded `by`, by the step's name, or `None` where none is recorded."""
    found = {}
    for checkpoint in read_sqlite_task(tmp_path / "store.db", task):
        match checkpoint.state:
            case {"result": _, "usage": _, **rest}:
                found[str(checkpoint.key)] = rest.get("by")
    return found


def test_each_model_call_records_who_answered_and_a_replay_reads_it(app, tmp_path):
    task = app.spawn("asking", {})
    named = MeteredInterpreter(
        llm=answerer(READER, replying("a parcel")),
        tools=unasked,
        judge=answerer(JUDGE, judging),
        models={"reconciler": answerer(RECONCILER, replying("book it"))},
    )
    out = ran(app, task, named)
    by = recorded(tmp_path, task)
    assert sorted(by.values(), key=str) == sorted(
        [READER.model_dump(), RECONCILER.model_dump(), JUDGE.model_dump()], key=str
    )
    again = MeteredInterpreter(
        llm=unasked, tools=unasked, judge=unasked, models={"reconciler": unasked}
    )
    assert ran(app, task, again) == out


def test_a_caller_that_names_no_one_records_no_one(app, tmp_path):
    task = app.spawn("asking", {})
    bare = MeteredInterpreter(
        llm=replying("a parcel"),
        tools=unasked,
        judge=judging,
        models={"reconciler": replying("book it")},
    )
    ran(app, task, bare)
    assert set(recorded(tmp_path, task).values()) == {None}


def test_each_model_call_s_span_names_who_answered():
    spans = []
    named = MeteredInterpreter(
        llm=answerer(READER, replying("a parcel")),
        tools=unasked,
        domain_layers=(traced(spans.append),),
    )
    named.run(AskLLM(messages="what is it?", response_schema=str))
    bare = MeteredInterpreter(
        llm=replying("a parcel"), tools=unasked, domain_layers=(traced(spans.append),)
    )
    bare.run(AskLLM(messages="what is it?", response_schema=str))
    shown = [genai_attributes(span) for span in spans]
    assert [
        (one.get("gen_ai.provider.name"), one.get("gen_ai.request.model")) for one in shown
    ] == [
        ("openai", "gpt-6-luna"),
        (None, None),
    ]


def test_a_kept_answer_names_the_model_that_gave_it_not_the_one_asked_now(tmp_path):
    """Two models given one cache identity share what is kept, so the second run's call is
    answered by the first model, and its checkpoint and span say so."""
    store = FileStore(tmp_path / "kept")
    by = []
    for name, reply in ((READER, "a parcel"), (RECONCILER, "a letter")):
        app = SqliteApp(str(tmp_path / (name.provider + ".db")))
        task = app.spawn("reading", {})
        spans = []
        interpreter = MeteredInterpreter(
            llm=answerer(name, replying(reply)),
            tools=unasked,
            domain_layers=(traced(spans.append),),
            cache=Cache(store, {AskLLM: "reader-v1"}),
        )
        ctx = SqliteTaskContext(app.conn, task, clock=app.clock)
        assert DurableHandler(ctx, interpreter).run(reading) == "a parcel"
        recorded = read_sqlite_task(tmp_path / (name.provider + ".db"), task)
        (state,) = [c.state for c in recorded if isinstance(c.state, dict) and "usage" in c.state]
        by.append((state["by"], genai_attributes(spans[0])["gen_ai.request.model"]))
        app.close()
    assert by == [(READER.model_dump(), "gpt-6-luna")] * 2


def reading():
    return (yield from ask_llm("read", "what is it?", str))


def test_a_model_asked_inside_another_call_does_not_answer_for_it():
    """A caller or a tool that asks a model of its own: the outer call's span names the caller it
    went to, and a tool's span names no model."""
    inner = MeteredInterpreter(llm=answerer(RECONCILER, replying("inner")), tools=unasked)

    def outer(op: AskLLM[Any]) -> tuple[Any, Usage]:
        return inner.run(AskLLM(messages=op.messages, response_schema=str)), USED

    def tool(op: CallTool[Any]) -> Any:
        return inner.run(AskLLM(messages=(), response_schema=str))

    spans = []
    interpreter = MeteredInterpreter(
        llm=answerer(READER, outer), tools=tool, domain_layers=(traced(spans.append),)
    )
    interpreter.run(AskLLM(messages=(), response_schema=str))
    interpreter.run(CallTool(name="look", result_schema=str))
    assert [span.answerer for span in spans] == [READER, None]
