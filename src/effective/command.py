"""A command line's one writer: a command returns what it says, and `run` renders and writes it.

    def main(argv: Sequence[str]) -> int:
        return run(command, argv)

A command is a function from its arguments to what it returns, and `run` is the one place a
command's text reaches a stream:

| the command returns | `run` writes                     | and exits with             |
|---------------------|----------------------------------|----------------------------|
| an `int`            | nothing                          | that code                  |
| `None`              | nothing                          | 0                          |
| a `Report`          | its text and a newline to stdout | its code, 0 unless it says |
| a `Refusal`         | its text and a newline to stderr | its code, 2 unless it says |
| a pydantic model    | its JSON and a newline to stdout | 0                          |

The text is a `Template`, which `run` renders with `effective.markdown.markdown`, or a `Markdown`
that processor rendered, such as a `table`'s. A `str` built any other way is refused by
the signature, so a report's values reach the stream escaped. A model is data, for a pipe: its
schema says what it holds, and its JSON is pydantic's.

Any argument parser fits in front: a cyclopts app is the command
`lambda argv: app(list(argv), result_action="return_value")`. The parser writes its own help and
the command returns `None`: the one text that reaches a stream past `run`.
"""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from string.templatelib import Template
from typing import TextIO, assert_never

from pydantic import BaseModel

from effective.markdown import Markdown, markdown

type Text = Template | Markdown


@dataclass(frozen=True)
class Report:
    """What a command found, written to stdout."""

    text: Text
    code: int = 0


@dataclass(frozen=True)
class Refusal:
    """Why a command would not run, written to stderr: by convention a usage error, so exit 2."""

    text: Text
    code: int = 2


type Said = int | Report | Refusal | BaseModel | None
"""What a command returns: its exit code, nothing, text and the code it exits with, or data."""


def run(command: Callable[[Sequence[str]], Said], argv: Sequence[str]) -> int:
    """Run `command` on `argv`, write what it returns, and give the exit code."""
    said: Said = command(argv)
    match said:
        case int() as code:
            return code
        case None:
            return 0
        case Report(text=text, code=code):
            _write(sys.stdout, text)
            return code
        case Refusal(text=text, code=code):
            _write(sys.stderr, text)
            return code
        case BaseModel() as data:
            _write(sys.stdout, data)
            return 0
        case unreachable:
            assert_never(unreachable)


def _write(stream: TextIO, text: Text | BaseModel) -> None:
    match text:
        case BaseModel():
            stream.write(text.model_dump_json(indent=2))
        case Markdown():
            stream.write(text)
        case Template():
            stream.write(markdown(text))
        case unreachable:
            assert_never(unreachable)
    stream.write("\n")
