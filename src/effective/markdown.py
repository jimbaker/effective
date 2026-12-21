"""Markdown as a t-string processor.

What an agent prints is markdown: a terminal renders it, a chat window renders it, and so does a
pipe through a renderer. A value spliced into it is text in that grammar, so a `|` in a value
splits a table cell, a `*` opens emphasis, and a newline then `#` starts a heading. `markdown`
renders a template's static text as the author wrote it, markup included, and each hole by what it
holds:

| a hole holding  | renders as                                                                    |
|-----------------|-------------------------------------------------------------------------------|
| a `Template`    | that template, rendered the same way, so the author's markup composes         |
| a `Markdown`    | itself, as rendered, so a table composes into a report                        |
| spec `code`     | a code span, its text unescaped, delimited by more backticks than it holds    |
| any other value | literal inline text, formatted by its spec, with markdown punctuation escaped |

A value's whitespace collapses to one space, so a newline in it cannot start a block; a
`Markdown` keeps its own, as the author's markup does.

`table` renders a GitHub-flavored table whose cells are templates or values, each on one line, so a
cell that spans lines is refused. Inside a cell a `|` that is not already escaped is, whether it is
static text, in a `Markdown` or in a code span, since no author means one to split the cell.

`markdown` and `table` return a `Markdown`, the type of text this processor rendered, so a
signature can ask for rendered markdown and a plain `str` is refused there.

`plain` renders a template as plain text: each hole's value formatted by its spec and its
whitespace collapsed, as `markdown` formats it, with nothing escaped. It is for a field of a
record that holds text, such as an approval's summary, which each renderer escapes in its own
grammar when it writes the record: a table as markdown, a page as HTML.
"""

import re
from collections.abc import Iterable, Sequence
from string.templatelib import Interpolation, Template
from typing import Any, assert_never
from unicodedata import combining, east_asian_width

from effective.templates import nested

PUNCTUATION = frozenset("\\`*_[]<>|~#&")
"""Characters escaped in a hole's text: each can open or close markdown here, or, as `&` can,
start an entity a renderer would resolve."""
RULE = 3
"""The fewest dashes a column's separator cell takes."""

_PIPE = re.compile(r"(?<!\\)((?:\\\\)*)\|")
"""A `|` that no backslash escapes: an even run of backslashes before it escapes only itself."""

_CONVERT = {"a": ascii, "r": repr, "s": str}

type Cell = Template | str | int | float


class SpansLines(ValueError):
    """A table cell rendered across lines, which would end its row."""

    def __init__(self, row: int, column: int) -> None:
        super().__init__(row, column)
        self.row = row
        self.column = column

    def __str__(self) -> str:
        return f"table: row {self.row}, column {self.column} spans lines"


class Markdown(str):
    """Text this processor rendered: markup the author wrote, and values escaped into it."""

    __slots__ = ()


def markdown(template: Template) -> Markdown:
    """The markdown `template` describes, each hole rendered as the table above says."""
    return _render(template, cell=False)


def table(head: Sequence[Cell], rows: Iterable[Sequence[Cell]]) -> Markdown:
    """A table with `head` as its header row and one row per element of `rows`, each as wide.

    Each column is padded to its widest cell, counted in terminal columns, so the table reads
    aligned whether or not anything renders it."""
    width = len(head)
    lines = [_cells(head), *(_cells(row) for row in rows)]
    if bad := [i for i, row in enumerate(lines[1:]) if len(row) != width]:
        raise ValueError(f"table: rows {bad} are not {width} cells wide")
    spanning = ((i, j) for i, row in enumerate(lines[1:]) for j, c in enumerate(row) if "\n" in c)
    if (cell := next(spanning, None)) is not None:
        raise SpansLines(*cell)
    widths = [max(RULE, *(_columns(line[i]) for line in lines)) for i in range(width)]
    rule = ["-" * w for w in widths]
    return Markdown(
        "\n".join(_row(_padded(line, widths)) for line in [lines[0], rule, *lines[1:]])
    )


def _cells(row: Sequence[Cell]) -> list[str]:
    return [_render(_as_template(value), cell=True) for value in row]


def _as_template(value: Cell) -> Template:
    match value:
        case Template():
            return value
        case str() | int() | float():
            return t"{value}"
        case unreachable:
            assert_never(unreachable)


def _padded(cells: Sequence[str], widths: Sequence[int]) -> list[str]:
    return [cell + " " * (w - _columns(cell)) for cell, w in zip(cells, widths, strict=True)]


def _columns(text: str) -> int:
    """The terminal columns `text` takes: two for a wide character, none for a combining mark."""
    return sum(0 if combining(c) else 2 if east_asian_width(c) in ("W", "F") else 1 for c in text)


def _row(cells: Sequence[str]) -> str:
    return f"| {' | '.join(cells)} |"


def plain(template: Template) -> str:
    """The plain text `template` describes: its static text, and each hole formatted by its spec,
    a nested template rendered the same way."""
    parts: list[str] = []
    for item in template:
        match item:
            case str() as text:
                parts.append(text)
            case Interpolation(value=value, expression=held) if (
                subs := nested(value, held)
            ) is not None:
                parts.extend(plain(sub) for sub in subs)
            case Interpolation() as hole:
                parts.append(_text(hole))
            case unreachable:
                assert_never(unreachable)
    return "".join(parts)


def _render(template: Template, *, cell: bool) -> Markdown:
    parts: list[str] = []
    for item in template:
        match item:
            case str() as text:
                parts.append(_PIPE.sub(r"\1\\|", text) if cell else text)
            case Interpolation(value=value, expression=held) if (
                subs := nested(value, held)
            ) is not None:
                parts.extend(_render(sub, cell=cell) for sub in subs)
            case Interpolation(value=Markdown() as rendered):
                parts.append(_PIPE.sub(r"\1\\|", rendered) if cell else rendered)
            case Interpolation(format_spec="code") as hole:
                span = _code(_text(hole, spec=""))
                parts.append(span.replace("|", "\\|") if cell else span)
            case Interpolation() as hole:
                parts.append(_escaped(_text(hole)))
            case unreachable:
                assert_never(unreachable)
    return Markdown("".join(parts))


def _text(hole: Interpolation, spec: str | None = None) -> str:
    value: Any = hole.value if hole.conversion is None else _CONVERT[hole.conversion](hole.value)
    return " ".join(format(value, hole.format_spec if spec is None else spec).split())


def _code(text: str) -> str:
    """`text` as a code span: a backtick run longer than any inside it, and a space inside each
    end when the text starts or ends with a backtick, so the span cannot close early; an empty
    text is one space, so its span is still a span."""
    fence = "`" * (max(map(len, re.findall("`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    text = text or " "
    return f"{fence}{pad}{text}{pad}{fence}"


def _escaped(text: str) -> str:
    return "".join("\\" + c if c in PUNCTUATION else c for c in text)
