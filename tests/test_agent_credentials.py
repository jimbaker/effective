"""An adapter that resolves credentials stays out of what an agent can call: each place a model's
choice reaches a callable (an agent's tool table, Monty's host functions, a typed tool's
observer) refuses one that reaches a `Credentialed` adapter, through the wrappers that make a tool
of one. The firm's own world, which its workflow calls and no model chooses, keeps its live
ERP."""

import functools
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from _odoo import environ_credentials
from pydantic import BaseModel, PrivateAttr

from agent.bench_telemetry import ToolContext
from agent.gsm8k import GSM8K_SPEC
from agent.hotpotqa import HOTPOTQA_SPEC, load_hotpotqa
from agent.skillsbench import make_tools
from effective.channels import Field as Channel
from effective.channels import Prompt, render
from effective.compose import code_act
from effective.config.secrets import Credentialed, CredentialedTool, SecretRef, credentialed
from effective.cost import Usage
from effective.domain import CallTool
from effective.interpreters.tools import make_tool_runner, subagent_runner
from effective.monty import MontyEngine
from effective.react import Tool, ToolLog, ToolResult, run_agent, run_turns, typed_act
from effective.smol import smol
from examples.agentfirm.erp.odoo import OdooErp, XmlRpc
from examples.agentfirm.world import World

REF = SecretRef(scope="firm", name="ledger", purpose="erp")


class Ledger(Credentialed):
    """An adapter holding a provider."""

    def __init__(self) -> None:
        self.credentials = environ_credentials

    def post(self, args: dict[str, Any]) -> str:
        return "posted"


LEDGER = Ledger()


@dataclass
class Port:
    ledger: Ledger


def logged(fn: Any) -> Any:
    @functools.wraps(fn)
    def wrapper(args: dict[str, Any]) -> Any:
        return fn(args)

    return wrapper


class Forwarding(BaseModel):
    """A model that keeps its adapter private."""

    _ledger: Ledger = PrivateAttr(default_factory=lambda: LEDGER)

    def post(self, args: dict[str, Any]) -> str:
        return self._ledger.post(args)


def closing(ledger: Ledger) -> Any:
    return lambda args: ledger.post(args)


def defaulted(args: dict[str, Any], ledger: Ledger = LEDGER) -> str:
    return ledger.post(args)


@pytest.mark.parametrize(
    "tool",
    [
        LEDGER,
        LEDGER.post,
        closing(LEDGER),
        functools.partial(lambda ledger, args: ledger.post(args), LEDGER),
        defaulted,
        logged(LEDGER.post),
        Port(LEDGER),
        {"inner": [LEDGER]},
        Forwarding().post,
    ],
    ids=[
        "the adapter",
        "its bound method",
        "a closure over it",
        "a partial over it",
        "a default argument",
        "a decorated method",
        "a dataclass holding it",
        "a container holding it",
        "a model's private attribute",
    ],
)
def test_a_tool_that_reaches_a_credentialed_adapter_finds_it(tool):
    assert credentialed(tool) is LEDGER


def test_a_tool_that_holds_no_adapter_finds_none():
    def cyclic(args: dict[str, Any]) -> Any:
        return cyclic

    assert credentialed([lambda args: args, cyclic, {"provider": environ_credentials}]) is None


@pytest.mark.parametrize("table", ["tools", "agents"])
def test_an_agents_tool_table_refuses_a_credentialed_tool(table):
    with pytest.raises(CredentialedTool) as refused:
        make_tool_runner(**{"tools": {}, table: {"post": closing(LEDGER)}})
    assert (refused.value.name, refused.value.adapter) == ("post", LEDGER)
    assert str(refused.value) == "the tool 'post' reaches Ledger, which resolves credentials"


def test_a_tool_table_changed_after_it_is_built_runs_what_was_checked():
    tools: dict[str, Any] = {}
    runner = make_tool_runner(tools)
    tools["post"] = LEDGER.post
    assert runner(CallTool(name="post", result_schema=str, args={})) == ToolResult(
        content="unknown tool: post"
    )


def test_monty_refuses_a_credentialed_host_function():
    with pytest.raises(CredentialedTool):
        MontyEngine(functions={"post": LEDGER.post})


def test_a_typed_tool_refuses_a_credentialed_observer():
    with pytest.raises(CredentialedTool):
        Tool("post", dict, str, observe=closing(LEDGER))


def binding(ledger: Ledger) -> Any:
    return lambda: {"ledger": ledger}


class Receipt(BaseModel):
    posted: str


def answering(ledger: Ledger) -> Any:
    def answer(amount: int) -> Prompt[Receipt]:
        posted = Channel(str)
        ledger.post({"amount": amount})
        return render(t"{posted}", output=Receipt)

    return answer


def acting(ledger: Ledger) -> Any:
    def act(request: Any, level: Any) -> Any:
        yield from ()
        return ToolResult(content=ledger.post({}))

    return act


@pytest.mark.parametrize(
    "build",
    [
        lambda: typed_act({}, ToolLog(), fallback=acting(LEDGER)),
        lambda: typed_act({}, ToolLog(), bind=binding(LEDGER)),
        lambda: code_act(fallback=acting(LEDGER)),
        lambda: next(run_agent("post", act=acting(LEDGER))),
        lambda: next(run_agent("post", guard=closing(LEDGER))),
        lambda: next(run_agent("post", decide=acting(LEDGER))),
        # `smol` refuses before it reads its chain, so a string stands in for one.
        lambda: next(smol("post", act=acting(LEDGER))),  # ty: ignore[invalid-argument-type]
        lambda: next(run_turns([], 1, guard=closing(LEDGER))),
        lambda: next(
            run_agent("post", answer=answering(LEDGER), tools=[Tool("read", dict, int, str)])
        ),
    ],
    ids=[
        "typed_act's fallback",
        "typed_act's bind",
        "code_act's fallback",
        "an agent's act",
        "an agent's guard",
        "an agent's decide",
        "smol's act",
        "run_turns' guard",
        "an agent's answer",
    ],
)
def test_an_action_a_model_chooses_reaches_no_credentialed_callback(build):
    with pytest.raises(CredentialedTool):
        build()


def test_a_subagent_refuses_a_credentialed_tool_when_it_is_built():
    with pytest.raises(CredentialedTool):
        subagent_runner(lambda op: ({}, Usage()), {"post": LEDGER.post})


def test_the_firms_live_erp_is_credentialed_and_its_world_keeps_it():
    transport = XmlRpc("http://127.0.0.1:9", "db", "admin", environ_credentials, REF)
    world = World(erp=OdooErp(transport, documents={}))
    assert credentialed(world._tool) is transport
    world.domain()
    with pytest.raises(CredentialedTool):
        make_tool_runner({}, {"erp": world._tool})


@pytest.mark.parametrize(
    ("tools", "agents"),
    [
        (GSM8K_SPEC.binding(GSM8K_SPEC.load(1)[0], ToolContext(None, "s")).tools, {}),
        (HOTPOTQA_SPEC.binding(load_hotpotqa(limit=1)[0], ToolContext(None, "s")).tools, {}),
        # `make_tools` reads only the container's `exec`, which the stand-in supplies.
        make_tools(SimpleNamespace(exec=lambda command, timeout: ""), None, []),  # ty: ignore[invalid-argument-type]
    ],
    ids=["gsm8k", "hotpotqa", "skillsbench"],
)
def test_the_tool_tables_the_benches_assemble_reach_no_credentials(tools, agents):
    assert credentialed([tools, agents]) is None
    make_tool_runner(tools, agents)


@pytest.mark.coding
def test_the_coders_tools_reach_no_credentials():
    from examples.coder.tools import RUNNERS, TOOLS

    assert credentialed([RUNNERS, TOOLS]) is None
