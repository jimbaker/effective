"""A command line's one writer: a command returns what it says, and `run` renders and writes it.

    def main(argv: Sequence[str]) -> int:
        return run(command, argv)

A command is a function from its arguments to what it returns, and `run` is the one place a
command's text reaches a stream:

| the command returns | `run` writes                         | and exits with             |
|---------------------|--------------------------------------|----------------------------|
| an `int`            | nothing                              | that code                  |
| `None`              | nothing                              | 0                          |
| a `Report`          | its text and a newline to stdout     | its code, 0 unless it says |
| a `Refusal`         | its text and a newline to stderr     | its code, 2 unless it says |
| a pydantic model    | its JSON and a newline to stdout     | 0                          |
| `Records`           | its models, as the stream needs them | 0                          |
| `Records`, refused  | its models, then the refusal         | the first nonzero code     |

The text is a `Template`, which `run` renders with `effective.markdown.markdown`, or a `Markdown`
that processor rendered, such as a `table`'s. A `str` built any other way is refused by
the signature, so a report's values reach the stream escaped. On a terminal the text is drawn
with rich when it is installed (the `tui` extra), and written as it is everywhere else. A model is
data, for a pipe: its schema says what it holds, its JSON is pydantic's, and `run` writes it as
JSON on a terminal too.

`Records` holds what a command found for a person or a program to read: one pydantic model or a
list of them, each by convention with a `kind` field, a `Literal` naming what it is, so a program
reading a mixed stream can tell them apart. Its format is chosen in this order: the one the
command names (from its own `--format` flag), then the environment's `EFFECTIVE_FORMAT`, then the
stream:

| stdout is  | a list of models                       | one model                   |
|------------|----------------------------------------|-----------------------------|
| a terminal | `md`: a table, a column for each field | `md`: a table of its fields |
| a pipe     | `jsonl`: a line of JSON for each one   | `json`: its JSON            |

Records that read poorly as a table, such as a story's steps, give an `outline`, which `md` writes
in place of the table. The other formats write the models all the same.

A model whose JSON is no object, such as a `RootModel[int]`, is a table of the one field `value`.
In a table, text renders as itself, a number, a boolean, or `null` as its JSON, and a list or an
object as its JSON in a code span. An `EFFECTIVE_FORMAT` that names no format is a `Refusal`.

Any argument parser fits in front: a cyclopts app is the command
`lambda argv: app(list(argv), result_action="return_value")`. The parser writes its own help and
the command returns `None`: the one text that reaches a stream past `run`.
"""

import io
import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from string.templatelib import Template
from typing import Literal, LiteralString, TextIO, assert_never, get_args

from pydantic import BaseModel, SerializeAsAny, TypeAdapter

from effective.markdown import Cell, Markdown, markdown, table

type Text = Template | Markdown | LiteralString
"""What a report or a refusal says: a template whose values the processor escapes, markdown it
rendered, or a literal, markup the author wrote with no value in it. A type checker admits a
literal and refuses text built from a value (`f"no {name}"`, `"no " + name`), which only a
template carries."""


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


type Format = Literal["md", "json", "jsonl"]
"""How records are written: Markdown for a person, JSON or a line of JSON each for a program."""

_FORMATS: dict[str, Format] = {format: format for format in get_args(Format.__value__)}

FORMAT_VARIABLE = "EFFECTIVE_FORMAT"
"""The environment variable that names a format for every command that writes records."""


@dataclass(frozen=True)
class Records:
    """What a command found, as one model or a list of them, and the format the command chose,
    if it chose one. A command that acted on some of its input before a refusal names the refusal
    in `refused`: the records of what it did go to stdout and the refusal to stderr, which it
    reaches even when no format writes the records, and the command exits with the first refusal's
    code."""

    found: BaseModel | Sequence[BaseModel]
    format: Format | None = None
    refused: Refusal | None = None
    outline: Text | None = None
    """What a person reads of them in place of a table."""


type Said = int | Report | Refusal | Records | BaseModel | None
"""What a command returns: its exit code, nothing, text and the code it exits with, or data."""

type Command = Callable[[Sequence[str]], Said]
"""A command: its arguments in, what it says out."""

type _Json = dict[str, _Json] | list[_Json] | str | int | float | bool | None
"""What a model's JSON mode dumps."""

_MODELS = TypeAdapter(list[SerializeAsAny[BaseModel]])


def run(command: Command, argv: Sequence[str]) -> int:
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
        case Records(found=found, format=chosen, refused=refused, outline=outline):
            shown = run(lambda argv: _shown(found, chosen, outline), argv)
            told = 0 if refused is None else run(lambda argv: refused, argv)
            return shown or told
        case BaseModel() as data:
            return run(lambda argv: _shown(data, "json"), argv)
        case unreachable:
            assert_never(unreachable)


def _shown(
    found: BaseModel | Sequence[BaseModel], chosen: Format | None, outline: Text | None = None
) -> Said:
    """Models in the format chosen, or the environment's, or the stream's: written as JSON, or a
    `Report` of their `outline`, or of their table, when the format is Markdown."""
    one, listed = _listed(found)
    named = chosen or os.environ.get(FORMAT_VARIABLE) or _streamed(sys.stdout, one)
    match _FORMATS.get(named):
        case None:
            return Refusal(t"{FORMAT_VARIABLE:code} is {named}: one of {', '.join(_FORMATS)}")
        case "md":
            return Report(_tabled(one, listed) if outline is None else outline)
        case "json" | "jsonl" as format:
            _json(sys.stdout, one, listed, format)
            return 0
        case unreachable:
            assert_never(unreachable)


def _write(stream: TextIO, text: Text) -> None:
    """Text on a stream: drawn by rich on a terminal when it is installed, else as Markdown."""
    match text:
        case Template():
            rendered = markdown(text)
        case str():
            rendered = text
        case unreachable:
            assert_never(unreachable)
    if stream.isatty():
        try:
            from rich.console import Console
            from rich.markdown import Markdown as Drawn
        except ImportError:
            pass
        else:
            Console(file=stream, force_terminal=True).print(Drawn(rendered))
            return
    stream.write(rendered)
    stream.write("\n")


def _listed(found: BaseModel | Sequence[BaseModel]) -> tuple[bool, list[BaseModel]]:
    """Whether a command found one model, and the models it found."""
    match found:
        case BaseModel():
            return True, [found]
        case Sequence():
            return False, list(found)
        case unreachable:
            assert_never(unreachable)


def _streamed(stream: TextIO, one: bool) -> Format:
    """The format a stream needs: Markdown on a terminal, JSON or lines of it on a pipe."""
    if stream.isatty():
        return "md"
    return "json" if one else "jsonl"


def jsonl(models: Sequence[BaseModel]) -> str:
    """The models as the lines of JSON a verb reads from `-`, as `--format jsonl` writes them."""
    written = io.StringIO()
    _json(written, False, list(models), "jsonl")
    return written.getvalue()


def _json(
    stream: TextIO, one: bool, listed: list[BaseModel], format: Literal["json", "jsonl"]
) -> None:
    """The models as pydantic writes them: one as JSON, a list as an array, or a line each."""
    match format:
        case "jsonl":
            for model in listed:
                stream.write(model.model_dump_json())
                stream.write("\n")
        case "json" if one:
            stream.write(listed[0].model_dump_json(indent=2))
            stream.write("\n")
        case "json":
            stream.write(_MODELS.dump_json(listed, indent=2).decode())
            stream.write("\n")
        case unreachable:
            assert_never(unreachable)


def _tabled(one: bool, listed: list[BaseModel]) -> Markdown:
    """A table of models: a column for each field, or for one model, a row for each field."""
    rows = [_fields(model.model_dump(mode="json")) for model in listed]
    if one:
        return table(["field", "value"], [[name, _cell(value)] for name, value in rows[0].items()])
    head = list(dict.fromkeys(name for row in rows for name in row)) or ["kind"]
    return table(head, [[_cell(row.get(name)) for name in head] for row in rows])


def _fields(dumped: _Json) -> dict[str, _Json]:
    """A model's fields by name, or a root model's JSON as the one field `value`."""
    match dumped:
        case dict():
            return dumped
        case list() | str() | int() | float() | None:
            return {"value": dumped}
        case unreachable:
            assert_never(unreachable)


def _cell(value: object) -> Cell:
    """A field's value in a table cell: text as itself, a number, a boolean, or `null` as its
    JSON, and a list or an object as its JSON in a code span."""
    match value:
        case str():
            return value
        case bool() | int() | float() | None:
            return json.dumps(value)
        case _:
            return t"{json.dumps(value):code}"
