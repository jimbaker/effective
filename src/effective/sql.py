"""The SQL boundary as a PEP 750 ``Template`` processor: the ``sqlite3`` half of the seam.

psycopg ≥ 3.3 takes a ``Template`` directly, so the Postgres/Absurd side of this repo already
writes its SQL the structural way::

    conn.execute(t"SELECT state FROM absurd.{c_tbl:i} WHERE task_id = {task_id}::uuid")

The stdlib ``sqlite3`` driver has no such support, and its native form is a string literal
beside a separate ``parameters`` tuple: the structure and its data split across two arguments a
reader has to zip up by eye. This module is the missing processor, so the two engines' SQL reads
the *same* at both boundaries::

    conn.execute(*bind(t"SELECT state FROM checkpoints WHERE task_id={task_id} AND name={name}"))

`bind` is a **processor**, not a formatter: it never flattens a value into the SQL text. Each
interpolation becomes a ``?`` placeholder plus one entry in ``Query.parameters``, in template
order, so the delimiter/data distinction the driver needs is a property of the *structure* rather
than of the author's discipline (immediate flattening is the Bobby Tables antipattern).
The f-string lives one layer down, in the render backend, where the structural decisions are
already made.

**What only the ``Template`` makes possible.** An f-string hands a processor a finished string;
a ``Template`` hands it position, arity, and each hole's source ``expression``. `bind` spends all
three on hazards a `%s`-and-a-tuple convention can only ask you to remember:

- a hole **inside a quoted SQL string literal** (``t"… LIKE '{prefix}%'"``) is refused. Rendered
  as text that would be a literal ``?`` *inside* the quotes and a parameter count that does not
  match: the classic silent break. The processor knows the hole's position in the statics, so
  it can say so and name the fix.
- a hole inside a ``"quoted identifier"`` or a comment — same knowledge, same refusal.
- a manual ``?`` in the static SQL is refused: mixing hand-written placeholders with
  interpolations silently permutes the parameter order.
- the format-spec slot is **owned by this DSL** (see `compose_key`, which reserves it the same
  way). ``{table:i}`` means *safely-quoted identifier*, spelled exactly
  as psycopg spells it so the two engines' SQL stays one vocabulary. Every other spec and every
  conversion is refused rather than silently dropped.
- a fragment (``{chosen:q}``, again psycopg's spelling) is a ``Template`` composed in place, so a
  query built from parts keeps its structure: each part's holes stay holes, bound in order, and
  meet the same refusals. Anything but a ``Template`` under ``:q`` is refused.
- a container value (``{ids}`` for an ``IN`` list) is refused with the fix named, instead of the
  driver's ``InterfaceError: unsupported type`` a stack frame later.

Every refusal names the offending **expression as the author wrote it** — that is the hole's
``expression``, which is exactly what an f-string throws away.

Scope: DB-API ``qmark`` paramstyle (``sqlite3``). Nothing here imports a driver — it is a pure
``Template`` processor over text, so it stays inside "keep the core DB-free". If ``sqlite3`` ever
accepts a ``Template`` itself, deleting `bind` is a mechanical unwrap of one call.
"""

import enum
import re
from string.templatelib import Interpolation, Template
from textwrap import dedent
from typing import Any, NamedTuple, assert_never

from effective.templates import NotATemplate, StrayTemplate, nested

IDENTIFIER_SPEC = "i"
"""The format spec that marks a hole as an **identifier** rather than a value — psycopg's own
spelling (`{table:i}`), kept verbatim so a reader moving between the Absurd and SQLite readers
sees one grammar rather than two dialects of it."""

SPREAD_SPEC = "*"
"""The format spec that unfolds a list or tuple into the SQL, one bound parameter for each element
with commas between (`VALUES ({row:*})`, `IN ({ids:*})`); `i*` unfolds it as quoted
identifiers (`{columns:i*}`). The arity reaches the text, which a single parameter cannot carry.
An empty list is the empty set: SQLite reads `x IN ()` as matching no row and `x NOT IN ()` as
matching every row, and refuses `VALUES ()` when it runs. An empty `i*` is refused, since no
SQL takes an empty list of names. (psycopg's `= ANY({ids})` reads an empty array the same way.)"""

FRAGMENT_SPEC = "q"
"""The format spec that marks a hole as a **fragment**: a `Template` of SQL composed in place, its
holes bound in order with the rest (`{chosen:q}`). psycopg's spelling, so a query composed of
parts reads alike on both engines."""

PLACEHOLDER = "?"
"""The qmark paramstyle's placeholder (PEP 249). Named so the processor, the manual-placeholder
refusal, and the tests agree by construction rather than by scattered literals."""


class Misuse(enum.Enum):
    """How a template misuses `bind`, which the refusal's message is said from."""

    NOT_A_NAME = enum.auto()  # `{x:i}` holds something other than a str
    EMPTY_NAME = enum.auto()
    NUL_IN_NAME = enum.auto()
    POSITION = enum.auto()  # inside a literal, a quoted identifier, or a comment
    CONVERSION = enum.auto()  # `{x!r}`
    PLACEHOLDER = enum.auto()  # a hand-written `?` in the static SQL
    UNKNOWN_SPEC = enum.auto()
    NOT_A_FRAGMENT = enum.auto()  # `{x:q}` holds something other than templates
    BARE_FRAGMENT = enum.auto()  # templates in a bare hole, which binds one value
    CONTAINER = enum.auto()  # a list, tuple, set, or dict in a bare hole
    NOT_A_SEQUENCE = enum.auto()  # `{x:*}` holds something other than a list or tuple
    NO_NAMES = enum.auto()  # `{x:i*}` holds an empty list, which no SQL takes


class SqlTemplateError(ValueError):
    """A SQL template the processor refuses to compose: how the template misuses it (`misuse`),
    the hole's source text (`expression`, `spec`, `conversion`), the refused value's type
    (`kind`), and where the hole sits (`region`), so a caller can act on the fields and a person
    reads the message.

    A `ValueError` because that is what a bad *argument* to a processor is (`compose_key` raises
    the same), and its own class so a caller — a lint, a test, a fallback path — can catch exactly
    this rather than every `ValueError` the driver family raises."""

    def __init__(
        self,
        misuse: Misuse,
        expression: str,
        *,
        spec: str = "",
        conversion: str = "",
        kind: str = "",
        region: _Region | None = None,
    ) -> None:
        super().__init__(misuse, expression)
        self.misuse, self.expression, self.spec = misuse, expression, spec
        self.conversion, self.kind, self.region = conversion, kind, region

    def __str__(self) -> str:  # noqa: C901 - one arm for each refusal, each a sentence
        hole = f"{{{self.expression}:{self.spec}}}" if self.spec else f"{{{self.expression}}}"
        match self.misuse:
            case Misuse.NOT_A_NAME:
                return dedent(f"""\
                    {hole} is a {self.kind}, not a str: an identifier is a name.
                    Drop the :{IDENTIFIER_SPEC} spec to bind it as a value.""")
            case Misuse.EMPTY_NAME:
                return f"{hole} is empty, which is not an identifier."
            case Misuse.NUL_IN_NAME:
                return f"{hole} contains a NUL, which cannot be quoted."
            case Misuse.POSITION:
                assert self.region is not None
                return f"interpolation {hole} is {_REGION_FIX[self.region]}."
            case Misuse.CONVERSION:
                return dedent(f"""\
                    interpolation {{{self.expression}!{self.conversion}}} carries a conversion.
                    A parameter is passed to the driver as a Python value, so converting it to
                    text here would bind a different value than the template says.
                    Convert it before composing.""")
            case Misuse.PLACEHOLDER:
                return dedent(f"""\
                    the SQL carries a manual {PLACEHOLDER!r} placeholder ({self.expression!r}):
                    mixing hand-written placeholders with interpolations permutes the parameter
                    order silently. Write the value as an interpolation instead.""")
            case Misuse.UNKNOWN_SPEC:
                return dedent(f"""\
                    interpolation {hole} carries a format spec this DSL does not define.
                    The slot belongs to the processor: {IDENTIFIER_SPEC!r} means a quoted
                    identifier, {SPREAD_SPEC!r} a list of values, {FRAGMENT_SPEC!r} a fragment
                    of SQL, and a bare hole is a bound parameter. Render the value before
                    composing.""")
            case Misuse.NOT_A_FRAGMENT:
                return dedent(f"""\
                    interpolation {hole} holds a {self.kind}, and {FRAGMENT_SPEC!r} marks a
                    fragment of SQL: a template, or a list of them.""")
            case Misuse.BARE_FRAGMENT:
                return dedent(f"""\
                    interpolation {hole} holds a template, or a list of them, in a bare hole,
                    which binds one value. Write {{{self.expression}:{FRAGMENT_SPEC}}} to compose
                    it as a fragment of SQL.""")
            case Misuse.CONTAINER:
                return dedent(f"""\
                    interpolation {hole} is a {self.kind}, and a driver binds one scalar per
                    placeholder. For an IN list, write {{{self.expression}:{SPREAD_SPEC}}}, so
                    the arity reaches the SQL; for a JSON column, serialize it first.""")
            case Misuse.NO_NAMES:
                return dedent(f"""\
                    interpolation {hole} holds no names, and no SQL takes an empty list of
                    identifiers. Leave the clause out when there are none.""")
            case Misuse.NOT_A_SEQUENCE:
                return dedent(f"""\
                    interpolation {hole} holds a {self.kind}, and {SPREAD_SPEC!r} unfolds a list
                    or tuple.""")
            case unreachable:
                assert_never(unreachable)


class Query(NamedTuple):
    """A composed statement: the SQL text and its bound parameters, kept apart.

    A `NamedTuple` for one concrete reason — it splats. ``conn.execute(*bind(t"…"))`` is the one
    canonical boundary form, and the splat is the visible seam between the two things DB-API keeps
    separate: ``sql`` is structure, ``parameters`` is data. Named fields keep it inspectable in a
    test or a log without positional guessing."""

    sql: str
    parameters: tuple[Any, ...]


class _Region(enum.Enum):
    """Where in the SQL text the scanner currently stands.

    States as data (the substrate's idiom, cf. `Phase`/`Inspection`): the scanner's whole job is to
    answer "may a hole appear *here*?", and only `OUTSIDE` may."""

    OUTSIDE = enum.auto()
    STRING = enum.auto()  # '…' — a value literal
    IDENTIFIER = enum.auto()  # "…" — a quoted identifier
    LINE_COMMENT = enum.auto()  # -- … to end of line
    BLOCK_COMMENT = enum.auto()  # /* … */


_REGION_FIX = {
    _Region.STRING: (
        "inside a quoted SQL string literal, where a placeholder is literal text: the driver "
        "would bind nothing and the parameter count would not match. Bind the whole value "
        "instead — t\"… LIKE {prefix + '%'}\", not t\"… LIKE '{prefix}%'\""
    ),
    _Region.IDENTIFIER: (
        'inside a "quoted identifier". Interpolate the identifier itself with the identifier spec '
        f'— t"… FROM {{table:{IDENTIFIER_SPEC}}}", which quotes it for you — not inside the quotes'
    ),
    _Region.LINE_COMMENT: "inside a `--` comment, where it would be discarded by the parser",
    _Region.BLOCK_COMMENT: "inside a `/* */` comment, where it would be discarded by the parser",
}


_OPENS = {
    "'": _Region.STRING,
    '"': _Region.IDENTIFIER,
    "--": _Region.LINE_COMMENT,
    "/*": _Region.BLOCK_COMMENT,
}
_CLOSES = {
    _Region.STRING: "'",
    _Region.IDENTIFIER: '"',
    _Region.LINE_COMMENT: "\n",
    _Region.BLOCK_COMMENT: "*/",
}
_TOKEN = re.compile(r"--|/\*|\*/|['\"\n?]")
"""Every byte that can move the scanner between regions, plus the placeholder it must notice.
Everything else in the SQL is inert to this scan — which is the point: the processor reads the
author's SQL only for *where a hole may stand*, and rewrites only the layout of its lines."""


def _advance(region: _Region, text: str) -> tuple[_Region, bool]:
    """Scan one static and return `(region at its end, saw a manual placeholder)`.

    Only an `OUTSIDE` placeholder counts: a `?` inside `'a?b'` is data. A doubled quote (`'it''s'`,
    SQLite's own escape) needs no special case — the second quote re-opens the literal the first
    one closed, so the parity works out on its own."""
    saw_placeholder = False
    for match in _TOKEN.finditer(text):
        token = match.group()
        if region is not _Region.OUTSIDE:
            if token == _CLOSES[region]:
                region = _Region.OUTSIDE
        elif token == PLACEHOLDER:
            saw_placeholder = True
        elif (opened := _OPENS.get(token)) is not None:
            region = opened
    return region, saw_placeholder


def quote_identifier(name: object, expression: str, spec: str = IDENTIFIER_SPEC) -> str:
    """Render one `{table:i}` hole: a double-quoted SQL identifier, embedded quotes doubled.

    The identifier is the one place a value legitimately becomes *structure*, so it is the one
    place an injection could re-enter — hence quoting here, once, in the processor, rather than at
    each call site. `expression` is the hole's source text, carried in so a refusal can name what
    the author wrote."""
    if not isinstance(name, str):
        raise SqlTemplateError(Misuse.NOT_A_NAME, expression, spec=spec, kind=type(name).__name__)
    if not name:
        raise SqlTemplateError(Misuse.EMPTY_NAME, expression, spec=spec)
    if "\x00" in name:
        raise SqlTemplateError(Misuse.NUL_IN_NAME, expression, spec=spec)
    return '"' + name.replace('"', '""') + '"'


def _composed(
    template: Template,
    text: list[str],
    parameters: list[Any],
    region: _Region,
    indent: str = "",
) -> _Region:
    """Append `template` to `text` and `parameters`, starting in `region`, and return the region
    its end leaves the SQL in. A fragment composes through here too, so its statics advance the
    same region and its holes meet the same refusals as its template's.

    A multiline template is laid out as its source shows it: each line that starts in the SQL
    itself loses the margin the source indented the template by and takes `indent`, the
    indentation of a fragment's hole; a blank first or last line, which a triple-quoted string
    adds, is dropped. A line that starts inside a string literal or a quoted identifier is data,
    and is kept as written."""
    statics, holes = template.strings, template.interpolations
    margin = _margin(statics, region)
    last = len(statics) - 1
    for n, static in enumerate(statics):
        region = _laid(static, text, region, _Layout(margin, indent, n == 0, n == last))
        if n < last:
            region = _hole(holes[n], text, parameters, region)
    return region


_LAID_OUT = (_Region.OUTSIDE, _Region.BLOCK_COMMENT)
"""The regions a line may start in and still be laid out: SQL, or a comment."""


def _margin(statics: tuple[str, ...], region: _Region) -> int | None:
    """The indentation the source gave a multiline template: the least of its lines that start in
    the SQL and hold more than space. `None` for a template on one line, kept as written."""
    widths: list[int] = []
    for static in statics:
        first, *lines = static.split("\n")
        region, _ = _advance(region, first)
        for line in lines:
            region, _ = _advance(region, "\n")
            if region in _LAID_OUT and line.strip():
                widths.append(len(line) - len(line.lstrip(" \t")))
            region, _ = _advance(region, line)
    return min(widths, default=0) if any("\n" in static for static in statics) else None


class _Layout(NamedTuple):
    """How one static of a template is laid out: the template's `margin` (`None` for one line),
    the `indent` its lines take, and whether it is the template's `first` or `last` static."""

    margin: int | None
    indent: str
    first: bool
    last: bool


def _laid(static: str, text: list[str], region: _Region, layout: _Layout) -> _Region:
    """Append one static to `text` as `layout` lays it out, and return the region its end
    leaves the SQL in; a manual placeholder in it is refused."""
    margin, indent = layout.margin, layout.indent
    first, *lines = static.split("\n")
    blank_first = margin is not None and layout.first and bool(lines) and not first.strip()
    region, placeholder = _advance(region, first)
    if not blank_first:
        text.append(first)
    for n, line in enumerate(lines):
        region, _ = _advance(region, "\n")
        starts_in_sql = region in _LAID_OUT
        region, saw = _advance(region, line)
        placeholder = placeholder or saw
        last_blank = layout.last and n == len(lines) - 1 and not line.strip()
        if margin is None or not starts_in_sql:
            text.append("\n" + line)
        elif last_blank:
            continue
        else:
            body = line[min(margin, len(line) - len(line.lstrip(" \t"))) :]
            # a line a hole goes on to fill takes the indent even before its text arrives
            indented = indent + body if body or n == len(lines) - 1 else ""
            # after a dropped blank first line, the first line starts where the hole stands
            text.append(body if blank_first and n == 0 else "\n" + indented)
    if placeholder:
        raise SqlTemplateError(Misuse.PLACEHOLDER, static.strip())
    return region


def _hole_indent(text: list[str]) -> str:
    """The indentation of the line the next hole sits on, which a fragment's later lines take."""
    line = "".join(text).rpartition("\n")[2]
    return line[: len(line) - len(line.lstrip())]


def _spread(hole: Interpolation, text: list[str], parameters: list[Any]) -> None:
    """Unfold `hole`'s list or tuple: a placeholder for each element under `*`, a quoted
    identifier for each under `i*`, with commas between."""
    if not isinstance(hole.value, list | tuple):
        raise SqlTemplateError(
            Misuse.NOT_A_SEQUENCE,
            hole.expression,
            spec=hole.format_spec,
            kind=type(hole.value).__name__,
        )
    # lint: totality(selection) — whether any element is a template, not a dispatch on one value
    if any(isinstance(element, Template) for element in hole.value):
        raise StrayTemplate(hole.expression, "spread, which binds each element as a value")
    if not hole.value and hole.format_spec != SPREAD_SPEC:
        raise SqlTemplateError(Misuse.NO_NAMES, hole.expression, spec=hole.format_spec)
    if hole.format_spec == SPREAD_SPEC:
        text.append(", ".join(PLACEHOLDER for _ in hole.value))
        parameters.extend(hole.value)
    else:
        text.append(
            ", ".join(
                quote_identifier(name, hole.expression, hole.format_spec) for name in hole.value
            )
        )


def _check_position(hole: Interpolation, region: _Region) -> None:
    """Refuse a hole inside a literal, an identifier, or a comment, and one with a conversion."""
    if region is not _Region.OUTSIDE:
        raise SqlTemplateError(Misuse.POSITION, hole.expression, region=region)
    if hole.conversion is not None:
        raise SqlTemplateError(Misuse.CONVERSION, hole.expression, conversion=hole.conversion)


def _hole(hole: Interpolation, text: list[str], parameters: list[Any], region: _Region) -> _Region:
    """Compose one hole in `region`: a quoted identifier, a fragment composed in place, or a bound
    parameter; and refuse a hole whose position, conversion, spec, or value cannot be one."""
    _check_position(hole, region)
    # `''` is an absent spec while `None` is an absent conversion — the sentinel
    # asymmetry `compose_key` documents; testing both the same way is the bug.
    match hole.format_spec, hole.value:
        case spec, _ if spec in (SPREAD_SPEC, IDENTIFIER_SPEC + SPREAD_SPEC):
            _spread(hole, text, parameters)
        case spec, name if spec == IDENTIFIER_SPEC:
            text.append(quote_identifier(name, hole.expression))
        case spec, value if (
            spec == FRAGMENT_SPEC and (parts := nested(value, hole.expression)) is not None
        ):
            for part in parts:
                region = _composed(part, text, parameters, region, _hole_indent(text))
        case spec, value if spec == FRAGMENT_SPEC:
            raise SqlTemplateError(
                Misuse.NOT_A_FRAGMENT, hole.expression, spec=spec, kind=type(value).__name__
            )
        case spec, _ if spec:
            raise SqlTemplateError(Misuse.UNKNOWN_SPEC, hole.expression, spec=spec)
        case _, value if nested(value, hole.expression) is not None:
            raise SqlTemplateError(Misuse.BARE_FRAGMENT, hole.expression)
        case _, list() | tuple() | set() | dict() as value:
            raise SqlTemplateError(Misuse.CONTAINER, hole.expression, kind=type(value).__name__)
        case _, value:
            text.append(PLACEHOLDER)
            parameters.append(value)
    return region


def bind(template: Template) -> Query:
    """Compose a `Template` into `(sql, parameters)` for a DB-API `qmark` driver (`sqlite3`).

    The one canonical boundary form is the splat::

        row = conn.execute(*bind(t"SELECT state FROM checkpoints WHERE name={name}")).fetchone()

    Every interpolation is a bound parameter — ``?`` in the text, the value in `parameters`, in
    template order — except a hole carrying a spec: ``:i`` a safely-quoted identifier, ``:*`` and
    ``:i*`` a list of values or identifiers, ``:q`` a fragment composed in place. Statics are
    the author's SQL: only their layout changes, so a multiline query reads as its source does.
    See the module docstring for what each refusal buys."""
    if not isinstance(template, Template):
        raise NotATemplate("bind", template)
    text: list[str] = []
    parameters: list[Any] = []
    _composed(template, text, parameters, _Region.OUTSIDE)
    return Query("".join(text), tuple(parameters))


__all__ = [
    "FRAGMENT_SPEC",
    "IDENTIFIER_SPEC",
    "PLACEHOLDER",
    "SPREAD_SPEC",
    "Misuse",
    "Query",
    "SqlTemplateError",
    "bind",
    "quote_identifier",
]
