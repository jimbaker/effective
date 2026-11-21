"""Judging one claim a reader proposed: does its quote state the value, for the question's own
subject? Asked of a second model, apart from the model that read the page."""

from collections.abc import Mapping
from enum import StrEnum
from string.templatelib import Template
from typing import Any

from pydantic import BaseModel, ConfigDict

from effective.api import Effect, ask_llm
from effective.channels import Field, render

RECONCILER = "reconciler"
"""The model route a judgment, and a grouping of judged values, is asked on: a model apart from
the one that read the page, which the interpreter names."""


class Verdict(StrEnum):
    """Whether a quote states a claim's value: in its own words, in part or by inference, or
    not."""

    yes = "yes"
    partly = "partly"
    no = "no"


class Subject(StrEnum):
    """Whether a quote is about the question's own subject, or something else."""

    main = "main"
    other = "other"


class Support(BaseModel):
    """A model's judgment of one claim's quote."""

    model_config = ConfigDict(frozen=True)

    supports: Verdict
    value: str
    subject: Subject
    reason: str


def judgment(question: str, cell: str, asks: str, claim: Mapping[str, Any]) -> Template:
    """What the model sees of one claim: the cell it is for, the value claimed, and the quote,
    fenced as data because it comes from the open web."""
    claimed, url, quote = claim["value"], claim["url"], claim["quote"]
    supports, value = Field(Verdict), Field(str)
    subject, reason = Field(Subject), Field(str)
    return t"""You check one claim a reader extracted from a web page, for research on {question}.
The cell asks: {cell}: {asks}.
The claimed value, the page's address, and the reader's quote from it:
{claimed:data}
{url:data}
{quote:data}

Does the quote state the value, in its own words, for {question}'s cell as asked? Answer "yes" only
if its words state it; "partly" if it states part of it, states it with a qualification, or lets
it be inferred (from an install command, a code sample, the page's topic); "no" if it does not, or
names the value in a sentence about something else: {supports}
The value the quote supports, in its shortest canonical form: "yes" or "no" for a yes/no cell, an
SPDX identifier for a license, a language's name, an organization's name without legal suffixes;
empty if it supports none: {value}
Is the quote about {question}'s main project, as the cell asks ("main"), or about something else,
such as a separate SDK or port, an integration, or another framework ("other")? {subject}
Why, in one sentence: {reason}"""


def canonical(text: str) -> str:
    return " ".join(text.lower().strip(" .").split())


def judge_claim(
    question: str, cells: Mapping[str, str], claim: Mapping[str, Any]
) -> Effect[Support]:
    cell = claim["cell"]
    prompt = render(judgment(question, cell, cells[cell], claim), output=Support)
    return (yield from ask_llm("judge", prompt.messages, Support, model=RECONCILER))


def stated(support: Support | None) -> bool:
    return (
        support is not None
        and support.supports == "yes"
        and support.subject == "main"
        and bool(canonical(support.value))
    )
