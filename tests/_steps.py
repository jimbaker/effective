"""A step's stored key as a test expects it, asked of the minter rather than spelled."""

from typing import Any

from effective.api import call_tool
from effective.domain import OpKind
from effective.handlers.base import op_key, step_key
from effective.keys import Key
from effective.ops import Step, WorkflowOp, step_name_text


def placed_step(name: str | Key, kind: OpKind, frames: str = "", occurrence: int = 1) -> str:
    """The stored key of a step named `name` whose op is of `kind`, under `frames`.

    ========================================================  =======================
    call                                                      stored
    ========================================================  =======================
    `placed_step("extract", "llm")`                           `step;llm:extract`
    `placed_step(react_key("turn"), "llm", "d:0;")`           `d:0;step;llm;react:turn`
    `placed_step(react_key("turn"), "llm", "sub:a;", 2)`      `sub:a;step;llm;react:turn#2`
    ========================================================  ======================="""
    return step_key(name, kind).prefixed(frames).occurrence(occurrence).stored()


def called_step(tool: str, frames: str = "") -> str:
    """The stored key of the step `call_tool(tool, ...)` yields, under `frames`, asked of the op
    it yields: a tool call names its step from the tool, so no `placed_step` spells it."""
    return op_key(called(tool)).prefixed(frames).stored()


def called(tool: str, args: dict[str, Any] | None = None) -> WorkflowOp:
    """The op `call_tool(tool, args, ...)` yields."""
    calling = call_tool(tool, args or {}, object)
    yielded = next(calling)
    calling.close()
    return yielded


def called_name(tool: str) -> str:
    """The name, as text, of the step `call_tool(tool, ...)` yields."""
    yielded = called(tool)
    assert isinstance(yielded, Step)
    return step_name_text(yielded.name)
