"""Judging one claim a reader proposed: does its quote state the value, for the question's own
subject? Asked of a second model, apart from the model that read the page."""

import unicodedata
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
    """Whether a quote answers a cell with a claim's value: yes, with the answer left open, or
    not."""

    yes = "yes"
    partly = "partly"
    no = "no"


class Subject(StrEnum):
    """Whether a quote is about the question's own subject or a part the cell names, or something
    else."""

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
    claimed, url, quote, about = claim["value"], claim["url"], claim["quote"], claim["about"]
    supports, value = Field(Verdict), Field(str)
    subject, reason = Field(Subject), Field(str)
    return t"""You check one claim a reader extracted from a web page, for research on {question}.
The cell asks: {cell}: {asks}.
The claimed value, the page's address, what the reader says the quote is about, and the reader's
quote:
{claimed:data}
{url:data}
{about:data}
{quote:data}

Does the quote answer {question}'s cell with the value? Judge it by what its words mean, as a
careful reader would, and not by whether they repeat the cell's.
- "yes": a reader would take the value as the answer from the quote.
- "partly": the quote names the value and leaves open whether it is the answer. A cell that asks
  for a default, a first, or a main one is left open by a quote that names one in use, or several
  alike. A command or a code sample leaves open what the project itself is.
- "no": the quote does not say it, or says it of something else.
{supports}
The value the quote supports, in its shortest canonical form: "yes" or "no" for a yes/no cell, an
SPDX identifier for a license, a language's name, an organization's name without legal suffixes;
empty if it supports none: {value}
What is the quote about? "main" if it is {question} itself, its repository, or its company, or a
part of it that the cell names; "other" if it is a part the cell does not name, such as one of its
SDKs when the cell asks about the project, or another project or company, or someone's copy or use
of it. The page's address and the reader's account may say which: {subject}
Why, in one sentence: {reason}"""


def canonical(text: str) -> str:
    """The form values are compared in, and reported in: the canonical form of itself, since a
    claim is counted under it and a cell settled under it."""
    return " ".join(unicodedata.normalize("NFC", text.lower()).split()).strip(" .")


def judge_claim(
    question: str, cells: Mapping[str, str], claim: Mapping[str, Any]
) -> Effect[Support]:
    cell = claim["cell"]
    prompt = render(judgment(question, cell, cells[cell], claim), output=Support)
    return (yield from ask_llm("judge", prompt.messages, Support, model=RECONCILER))


def stated(support: Support) -> bool:
    """The quote states a value, for the question's own subject."""
    return (
        support.supports == "yes" and support.subject == "main" and bool(canonical(support.value))
    )
