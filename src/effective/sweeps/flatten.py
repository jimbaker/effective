"""The flatten rule's other spellings, gated: text assembled from values outside a processor, and
text written past `effective.command`.

    python -m effective.sweeps.flatten --gate src           # the gate `effective.gates` runs
    python -m effective.sweeps.flatten src                  # report, no exit code
    python -m effective.sweeps.flatten --init-baseline src  # bootstrap, keeping reasons

The f-string sweep counts one way to flatten values into text. A `+`, a `str.join`, a
`str.format` and a `%` are the same flatten spelled otherwise. The four assembly shapes count where
a string literal meets a value, an operand that is not itself a literal; `print`, `write` and
`markdown` count every reference:

| shape      | a site                                                                       |
|------------|------------------------------------------------------------------------------|
| `print`    | a reference to the builtin `print`, called or passed, whatever its arguments |
| `write`    | `sys.stdout.write` or `sys.stderr.write`, by attribute or imported name      |
| `concat`   | a `+` chain or a `+=` holding a string literal and a value                   |
| `join`     | `"sep".join(...)` over a display, a comprehension or a `map` of a value      |
| `format`   | `"...".format(...)`, `.format_map(...)` or `str.format("...", ...)`, a value |
| `percent`  | `"..." % values`, a value among them                                         |
| `markdown` | a call to `effective.markdown.Markdown`, by imported name or its module      |

An assembly with an f-string among its operands or elements, or inside an f-string's hole, is the
f-string sweep's, so the two sweeps count one assembly once. A `join` element that calls a
function is read as text a renderer made, so `"\\n".join(_row(r) for r in rows)` and
`"\\n".join(map(_row, rows))` are not counted; a call to `str`, `repr`, `ascii` or `format` is a
value converted, and is, mapped or called.

**Where each shape is allowed.**

| shape                                 | allowed in                                            |
|---------------------------------------|-------------------------------------------------------|
| `print`, `write`                      | nowhere: `effective.command.run` writes for a command |
| `markdown`                            | `effective.markdown`, the processor that renders      |
| `concat`, `join`, `format`, `percent` | the f-string sweep's two designated positions         |

The two designated positions are a processor's render backend (the f-string sweep's `DESIGNATED`)
and a structured exception's `__str__`, recognized as that sweep recognizes them; a class derived
from one of effective's exceptions is one. A raise that assembles its message is a finding, as
there.

**Unscanned**, so a site of one of these shapes passes:

- a sequence assembled first and joined by name: `parts = [a, str(b)]` then `" ".join(parts)`;
- `"sep".join` over a call other than `map`, as `" ".join(sorted(names))`, and a `map` of a
  lambda;
- a stream bound to a name and written later (`out = sys.stdout`), `sys.stdout.buffer`,
  `os.write`, and a stream passed as `file=` to anything but `print`;
- `print` shadowed by a binding in its module, and a writer other than `print`: `logging`,
  `click.echo`, `rich`;
- `%` or `.format` on a format string held in a name, since `a % b` is arithmetic as often;
- `string.Template`, `textwrap`, and `str.join` called as `str.join(sep, parts)`.

Where ruff's UP031 and UP032 fire on a `%` or a `.format`, this counts the site too, and a `noqa`
for ruff leaves the count. The baseline is keyed on `(path, shape, statics)` and never a line
number, records each entry's reason and how many sites share it, and reads as the f-string
sweep's does: `scripts/flatten-baseline.txt` in the tree the gate runs in, and its private
counterpart where a manifest says a file does not ship. The gate fails on growth and on any entry
that no longer reproduces, so the record can only shrink.
"""

import argparse
import ast
import pathlib
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from typing import TypeIs

from effective.command import Report, run
from effective.markdown import table
from effective.sweeps.fstring import (
    RAISE,
    _designated,
    _enclosing,
    _exception_classes,
    _files,
    _grammar,
    _package_trees,
    configured_backends,
    shipping,
)

BASELINE = pathlib.Path("scripts/flatten-baseline.txt")
PRIVATE_BASELINE = pathlib.Path("scripts/flatten-private-baseline.txt")
"""A second baseline, if present, for the files a tree's manifest says do not ship."""

OUTPUT = "output -> effective.command.run"
LAUNDERED = "a str marked rendered -> effective.markdown"
CONVERSIONS = frozenset({"str", "repr", "ascii", "format"})
STREAMS = frozenset({"stdout", "stderr"})

Entry = tuple[str, str, str]
"""`(path, shape, statics)`."""

type Site = tuple[str, int, str, str, str]
"""`(path, line, shape, statics, reason)`."""


def _literal(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and not isinstance(node.value, bytes)


def _text(node: ast.AST) -> TypeIs[ast.Constant]:
    match node:
        case ast.Constant(value=str()):
            return True
    return False


def _interpolating(node: ast.AST) -> bool:
    return isinstance(node, ast.JoinedStr) and any(
        isinstance(v, ast.FormattedValue) for v in node.values
    )


def _value(node: ast.AST) -> bool:
    """Whether `node` is a value this sweep counts: neither a literal nor an f-string with a hole,
    which the f-string sweep counts."""
    return not _literal(node) and not _interpolating(node)


def _statics(nodes: Sequence[ast.AST]) -> str:
    """The literal text among `nodes`, an f-string's static parts included, in order."""
    out: list[str] = []
    for node in nodes:
        match node:
            case ast.Constant(value=str() as text):
                out.append(text)
            case ast.JoinedStr(values=values):
                out.extend(
                    v.value
                    for v in values
                    if isinstance(v, ast.Constant) and isinstance(v.value, str)
                )
    return "".join(out)


def _operands(node: ast.expr) -> list[ast.expr]:
    """The operands of a `+` chain, left to right."""
    match node:
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            return [*_operands(left), *_operands(right)]
    return [node]


def _element_is_a_value(node: ast.expr) -> bool:
    """Whether a joined element is a value: a call is a renderer's text unless it converts."""
    match node:
        case ast.Call(func=ast.Name(id=name)):
            return name in CONVERSIONS
        case ast.Call():
            return False
    return _value(node)


def _joins_a_value(argument: ast.expr) -> bool:
    match argument:
        case ast.List(elts=elements) | ast.Tuple(elts=elements) | ast.Set(elts=elements):
            if any(_interpolating(e) for e in elements):
                return False  # the f-string sweep's
            return any(_element_is_a_value(e) for e in elements)
        case ast.ListComp(elt=element) | ast.SetComp(elt=element) | ast.GeneratorExp(elt=element):
            return _element_is_a_value(element)
        case ast.Call(func=ast.Name(id="map"), args=[ast.Name(id=function), *_]):
            return function in CONVERSIONS
    return False


class _Spellings:
    """How `tree` spells the builtin `print` and the two standard streams."""

    def __init__(self, tree: ast.Module) -> None:
        self.sys: set[str] = set()
        self.streams: set[str] = set()
        self.markdown_class: set[str] = set()
        self.markdown_module: set[str] = set()
        bound: set[str] = set()
        for node in ast.walk(tree):
            match node:
                case ast.Import(names=aliases):
                    self.sys |= {a.asname or a.name for a in aliases if a.name == "sys"}
                    self.markdown_module |= {
                        a.asname or a.name for a in aliases if a.name == "effective.markdown"
                    }
                    bound |= {a.asname or a.name for a in aliases}
                case ast.ImportFrom(module=module, names=aliases):
                    if module == "sys":
                        self.streams |= {a.asname or a.name for a in aliases if a.name in STREAMS}
                    if module == "effective.markdown":
                        self.markdown_class |= {
                            a.asname or a.name for a in aliases if a.name == "Markdown"
                        }
                    if module == "effective":
                        self.markdown_module |= {
                            a.asname or a.name for a in aliases if a.name == "markdown"
                        }
                    bound |= {a.asname or a.name for a in aliases}
                case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                    bound.add(name)
                case ast.ClassDef(name=name) | ast.arg(arg=name):
                    bound.add(name)
                case ast.Name(id=name, ctx=ast.Store() | ast.Del()):
                    bound.add(name)
        self.print_is_builtin = "print" not in bound

    def marks_rendered(self, call: ast.Call) -> bool:
        """Whether `call` constructs effective's `Markdown`, by imported name or module."""
        match call.func:
            case ast.Name(id=name):
                return name in self.markdown_class
            case ast.Attribute(value=ast.Name(id=module), attr="Markdown"):
                return module in self.markdown_module
            case ast.Attribute(
                value=ast.Attribute(value=ast.Name(id="effective"), attr="markdown"),
                attr="Markdown",
            ):
                return True
        return False

    def writes(self, node: ast.AST) -> str | None:
        """The output shape `node` names, if it names one."""
        match node:
            case ast.Name(id="print", ctx=ast.Load()) if self.print_is_builtin:
                return "print"
            case ast.Attribute(value=ast.Name(id="builtins"), attr="print"):
                return "print"
            case ast.Attribute(
                value=ast.Attribute(value=ast.Name(id=module), attr=stream), attr="write"
            ) if module in self.sys and stream in STREAMS:
                return "write"
            case ast.Attribute(value=ast.Name(id=stream), attr="write") if stream in self.streams:
                return "write"
        return None


def _assembly(node: ast.AST, parent: ast.AST | None) -> tuple[str, str] | None:
    """`(shape, statics)` when `node` assembles text from a value."""
    match node:
        case ast.BinOp(op=ast.Add()) if not (
            isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add)
        ):
            operands = _operands(node)
            if any(_interpolating(o) for o in operands):
                return None  # the f-string sweep's
            if any(_text(o) for o in operands) and any(_value(o) for o in operands):
                return "concat", _statics(operands)
        case ast.AugAssign(op=ast.Add(), value=value) if _text(value):
            return "concat", _statics([value])
        case ast.Call(func=ast.Attribute(value=sep, attr="join"), args=[argument]) if _text(
            sep
        ) and _joins_a_value(argument):
            elements = getattr(argument, "elts", [])
            return "join", _statics([sep, *elements])
        case ast.Call(
            func=ast.Attribute(value=form, attr="format" | "format_map"), args=args, keywords=kw
        ) if _text(form) and any(_value(a) for a in [*args, *(k.value for k in kw)]):
            return "format", _statics([form])
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id="str"), attr="format"),
            args=[form, *args],
            keywords=kw,
        ) if _text(form) and any(_value(a) for a in [*args, *(k.value for k in kw)]):
            return "format", _statics([form])
        case ast.BinOp(left=form, op=ast.Mod(), right=values) if _text(form) and not (
            _literal(values)
            or (isinstance(values, ast.Tuple) and not any(_value(e) for e in values.elts))
        ):
            return "percent", _statics([form])
    return None


def findings(paths: list[str]) -> list[Site]:
    """Every site of a shape in the table above that stands outside its allowed position."""
    parsed = []
    for path in _files(paths):
        try:
            parsed.append((path, ast.parse(path.read_text())))
        except SyntaxError:
            continue
    exceptions = _exception_classes([tree for _, tree in parsed] + list(_package_trees()))
    backends = configured_backends()
    return [site for path, tree in parsed for site in _sites(path, tree, exceptions, backends)]


def _sites(
    path: pathlib.Path,
    tree: ast.Module,
    exceptions: frozenset[str],
    backends: frozenset[tuple[pathlib.Path, str]],
) -> Iterator[Site]:
    parent = _enclosing(tree)
    spellings = _Spellings(tree)
    for node in (node for node in ast.walk(tree) if isinstance(node, ast.expr | ast.stmt)):
        above = parent.get(node)
        if shape := spellings.writes(node):
            call = above if isinstance(above, ast.Call) and above.func is node else None
            yield (str(path), node.lineno, shape, _statics(call.args) if call else "", OUTPUT)
            continue
        if isinstance(node, ast.Call) and spellings.marks_rendered(node):
            yield (str(path), node.lineno, "markdown", "", LAUNDERED)
        if (assembled := _assembly(node, above)) is None:
            continue
        chain, cur = [], node
        while cur in parent:
            cur = parent[cur]
            chain.append(cur)
        if any(_interpolating(c) for c in chain) or _designated(path, chain, exceptions, backends):
            continue  # inside an f-string the f-string sweep counts, or a designated position
        shape, statics = assembled
        raised = any(isinstance(c, ast.Raise) for c in chain)
        yield (str(path), node.lineno, shape, statics, RAISE if raised else _reason(statics))


def _reason(statics: str) -> str:
    grammar = _grammar(statics)
    return "text -> effective.markdown" if grammar == "text" else grammar


def load_baseline() -> dict[Entry, tuple[str, int]]:
    """Each entry's reason and how many sites share its key."""
    entries: dict[Entry, tuple[str, int]] = {}
    for file in (BASELINE, PRIVATE_BASELINE):
        if not file.exists():
            continue
        for line in file.read_text().splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            path, shape, rest = line.split(" :: ", 2)
            literal, reason = rest.rsplit(" :: ", 1)
            count = 1
            if reason.strip().isdigit():
                count = int(reason)
                literal, reason = literal.rsplit(" :: ", 1)
            entries[(path.strip(), shape.strip(), ast.literal_eval(literal))] = (
                reason.strip(),
                count,
            )
    return entries


def write_baseline(entries: dict[Entry, tuple[str, int]]) -> None:
    """Write `entries` to the shared baseline, and a private file's to the private baseline where
    this tree keeps a manifest."""
    ships = shipping()
    shared = {k: v for k, v in entries.items() if ships(k[0])}
    private = {k: v for k, v in entries.items() if not ships(k[0])}
    BASELINE.write_text(_baseline_text(HEAD, shared))
    if private:
        PRIVATE_BASELINE.write_text(_baseline_text(PRIVATE_HEAD, private))
    else:
        PRIVATE_BASELINE.unlink(missing_ok=True)


HEAD = """\
# flatten baseline: sites recorded as accepted, so the gate can fail on GROWTH.
#
# Format:  <path> :: <shape> :: <statics, as a Python literal> :: <why, and what should own it>
#          [:: <how many sites share the key, when more than one>]
#
# A shape is `print` or `write`, text written past `effective.command.run`, or `concat`, `join`,
# `format` or `percent`, text assembled from a value outside a processor's render backend and a
# structured exception's `__str__`. The gate fails on a site NOT counted, and on a count nothing
# produces, so this file can only shrink.
#
# Keyed on (path, shape, statics), never a line number: an edit above a site keeps its entry.
"""

PRIVATE_HEAD = """\
# Private entries for scripts/flatten-baseline.txt: sites in files that do not ship. Same format.
"""


def _baseline_text(head: str, entries: dict[Entry, tuple[str, int]]) -> str:
    """The baseline file: `head`, then a line per entry, its statics stored as a Python literal so
    a `::` or a newline inside them cannot be read as the field separator."""
    lines = [
        f"{p} :: {shape} :: {s!r} :: {r}" + (f" :: {n}" if n > 1 else "")
        for (p, shape, s), (r, n) in sorted(entries.items())
    ]
    return f"{head}\n" + "".join(f"{line}\n" for line in lines)


def _sweep(argv: Sequence[str]) -> Report:
    ap = argparse.ArgumentParser(prog="python -m effective.sweeps.flatten")
    ap.add_argument("paths", nargs="*", default=["src"])
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--init-baseline", action="store_true")
    args = ap.parse_args(argv)

    found = findings(args.paths or ["src"])
    counts = Counter((p, shape, s) for p, _, shape, s, _ in found)
    live = {(p, shape, s): (r, counts[(p, shape, s)]) for p, _, shape, s, r in found}
    baseline = load_baseline()

    if args.init_baseline:
        # an entry keeps the reason a reader wrote for it; a new one gets the default
        write_baseline({k: (baseline.get(k, v)[0], v[1]) for k, v in live.items()})
        return Report(t"wrote {len(live)} entries, {len(found)} sites")

    if not args.gate:
        rows = [
            [t"{p:code}", line, shape, t"{r:code}", t"{s[:60]!r:code}"]
            for p, line, shape, s, r in sorted(found)
        ]
        listing = table(["path", "line", "shape", "reason", "statics"], rows)
        return Report(t"{listing}\n\n{len(found)} sites outside a designated position")

    new = {k: v for k, v in live.items() if v[1] > baseline.get(k, ("", 0))[1]}
    stale = {k: v for k, v in baseline.items() if v[1] > live.get(k, ("", 0))[1]}
    rows = [
        [
            t"{p:code}",
            shape,
            t"{s[:60]!r:code}",
            t"{r:code}",
            baseline.get((p, shape, s), ("", 0))[1],
            n,
            "new",
        ]
        for (p, shape, s), (r, n) in sorted(new.items())
    ] + [
        [
            t"{p:code}",
            shape,
            t"{s[:60]!r:code}",
            t"{r:code}",
            n,
            live.get((p, shape, s), ("", 0))[1],
            "stale",
        ]
        for (p, shape, s), (r, n) in sorted(stale.items())
    ]
    summary = t"flatten-sweep: {len(baseline)} baselined, {len(new)} new, {len(stale)} stale"
    if not rows:
        return Report(summary)
    head = ["path", "shape", "statics", "reason", "baselined", "found", "finding"]
    return Report(
        t"{table(head, rows)}\n\n{summary}\n\n"
        t"A new site wants the processor its reason names, or `effective.command.run` for output;"
        t" a stale entry is a count to lower to what was found.",
        code=1,
    )


def main(argv: Sequence[str] | None = None) -> int:
    return run(_sweep, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
