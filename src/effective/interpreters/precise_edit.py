"""Precise-edit channel — a diff is a `Gated` output channel (the data axis on the
code-edit boundary).

The key move: the model emits a structured `Edit` (path / old / new); a `Gated` channel
checks that `old` matches the target file **exactly once** in a recorded snapshot, and
a breach returns a `Repair` that drives a bounded re-emit — malformed patches never
reach the world. Two precisions make it sound, not cute:

1. **The gate is pure because the snapshot is recorded.** File content threads into the
   predicate as a closure, so the gate is a pure function of recorded data — the whole
   resolve/Repair loop is replay-exact and a reader can compute the gate's answer from
   the trace (strictly more legible than a `git apply --check` gate).
2. **The Gate checks; the Action applies.** This module is *only* the emission guardrail
   (data axis: `Gated` → `Repair` → bounded re-emit). Applying an accepted edit is a
   separate control-axis concern — an `actions=` cascade-gated op, where a stale snapshot
   that passed the gate but fails the apply returns a typed observation and the loop
   continues.

This is the typed-extractor pattern (`TypedField` + `FormGate`) pointed at code editing, and the
repo's first real `Gated` channel. Agent-layer coding support: imports effective + agent only.
"""

from collections.abc import Callable, Mapping
from string.templatelib import Template
from typing import Any, assert_never

from pydantic import BaseModel

from effective.channels import Gated, Repair, render
from effective.cost import Usage
from effective.domain import AskLLM
from effective.interpreters.openai import (
    Price,
    messages_to_openai,
    resolve_price,
    resolve_repairing,
)


class Edit(BaseModel):
    """One minimal, anchored edit — `old` must appear exactly once in the target file."""

    path: str
    old: str
    new: str


class EditResponse(BaseModel):
    """The channel output: a single gated `edit` (the wrapper the one `Gated` channel
    resolves into — one channel named `edit`, one field `edit`)."""

    edit: Edit


_ANCHOR_HINT = (
    "old must match the target file exactly once — copy more surrounding lines to anchor it"
)


def edit_template(snapshot: Mapping[str, str], failure: str) -> Template:
    """A precise-edit prompt whose `edit` slot is a `Gated` channel. The gate closes over
    the recorded `snapshot` (path -> file content), so it is a pure predicate over recorded
    data — no I/O in the channel."""

    def applies(e: Edit) -> bool:
        return snapshot.get(e.path, "").count(e.old) == 1

    edit = Gated(Edit, applies, _ANCHOR_HINT)
    return t"""Fix the failing test with ONE minimal, anchored edit.

Test failure:
{failure}

Respond with a JSON object with exactly this key:
  "edit" (object with "path", "old", "new"): {edit}"""


def make_precise_editor(
    client: Any,
    *,
    snapshot: Mapping[str, str],
    model: str = "gpt-5-nano",
    price: Price | None = None,
    extra: dict[str, Any] | None = None,
    max_repairs: int = 2,
) -> Callable[[AskLLM[Any]], tuple[Edit | None, Usage]]:
    """An LLMCall for an edit-emitting AskLLM: render the `Gated` edit template over a
    recorded ``snapshot``, call the model in JSON mode, resolve + repair. The op's last
    message is the test-failure text; the snapshot threads in as the gate's closure.

    ``snapshot`` is the recorded file content at edit time — in a live loop it arrives
    via a ``read_file`` op each turn; here it is passed in, which keeps this module the
    pure emission guardrail."""
    price = resolve_price(model, price)
    extra = extra if extra is not None else {"reasoning_effort": "low"}

    def edit(op: AskLLM[Any]) -> tuple[Edit | None, Usage]:
        failure = op.messages[-1]["content"] if op.messages else ""
        prompt = render(edit_template(snapshot, failure), output=EditResponse)
        answered, usage = resolve_repairing(
            client,
            model=model,
            price=price,
            extra=extra,
            prompt=prompt,
            messages=messages_to_openai(prompt.messages),
            max_repairs=max_repairs,
        )
        # The guardrail unsatisfied within the repairs is no safe edit: the caller treats `None`
        # as a denied observation, never a silent bad patch.
        match answered:
            case EditResponse(edit=found):
                return found, usage
            case Repair():
                return None, usage
            case unreachable:
                assert_never(unreachable)

    return edit
