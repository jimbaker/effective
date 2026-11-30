"""The formal READMEs' module tables, written from the declaration indexes; the sketches'
coverage of what they list; and the sketches' reading order.

The ladder's sections are its sketches, each `formal/sketches/<id>.md` read with its
`formal/correspondence/<id>.md`. `formal/lean/README.md` gets a row for each module with a
declaration in `formal/lean/declarations.txt`: its file, the heading of its module docstring, and
the sections that cite its file. `formal/quint/README.md` gets a row for each model the Quint
index (`formal/quint/declarations.txt`) names: its file, the first sentence of its header comment,
and the sections citing it. A section cites a file as the docs gate's citations do
(`link_check.formal_file`): a backticked repo path, or a suffix of exactly one tracked path. Each
table sits between the two marker lines below, so a file added to an index appears in it.

Every file the tables list is either cited by a section or named in `formal/coverage.md`'s
uncovered list, between the uncovered markers, with its reason. A file that is neither, a listed
file a section cites, and a listed name that resolves to no file listed in a table each fail.

The sketches are held to `formal/README.md`'s reading order: each sketch is in the order once and
in the technique index, has its correspondence page, and needs (its `**Needs.**` paragraph's
links) only sketches the order puts before it. The README holds no numbered rung (`## N.`) and no
second uncovered list.

`just docs-check` runs the check, so an edit that changes a file's sections fails until the
tables are rewritten.

Usage:
    uv run python scripts/formal_modules.py          # rewrite the tables in place
    uv run python scripts/formal_modules.py --check  # fail on a stale table or an uncovered file
"""

import re
import sys
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_check import BACKTICK_RE, FORMAL_FILE_RE, formal_file
from markdown_it import MarkdownIt
from markdown_it.token import Token

REPO = Path(__file__).resolve().parent.parent
LEAN = REPO / "formal" / "lean"
INDEX = LEAN / "declarations.txt"
README = LEAN / "README.md"
QUINT = REPO / "formal" / "quint"
QUINT_INDEX = QUINT / "declarations.txt"
QUINT_README = QUINT / "README.md"
LADDER = REPO / "formal" / "README.md"
SKETCHES = REPO / "formal" / "sketches"
CORRESPONDENCE = REPO / "formal" / "correspondence"
COVERAGE = REPO / "formal" / "coverage.md"
BEGIN = "<!-- modules: written by scripts/formal_modules.py from declarations.txt -->"
END = "<!-- /modules -->"
UNCOVERED = "<!-- uncovered: the files no sketch cites, each with its reason -->"
UNCOVERED_END = "<!-- /uncovered -->"
UNCITED = "no sketch cites it"
UNCITED_HOW = (
    "cite it from a sketch or its correspondence page, or list it, with its reason, in {where}'s "
    "uncovered list"
)
CITED_TOO = "listed as uncovered, but {sections} cites it"
UNTABLED = "listed as uncovered, but no table lists it"
ORDER = "<!-- order: the sketches in reading order -->"
ORDER_END = "<!-- /order -->"
TECHNIQUES = "<!-- techniques: the sketches by proof technique -->"
TECHNIQUES_END = "<!-- /techniques -->"
ID = re.compile(r"[a-z0-9-]+")
MARKDOWN = MarkdownIt("commonmark").enable("table")
PREFIX = re.compile(r"^Effective(?: —|:|,)\s*")  # the library's name, which the table repeats
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")  # CommonMark's fence: its character and length


def modules(index: str) -> list[str]:
    """The modules (Lean) or files (Quint) the index names, in its order, each once."""
    return list(dict.fromkeys(line.split(" ", 1)[0] for line in index.splitlines() if line))


def heading(source: str) -> str:
    """The first `# ` line of the module docstring (`/-! ... -/`), without the library's name,
    with a table cell's delimiter escaped."""
    doc = re.search(r"/-!(.*?)-/", source, re.DOTALL)
    title = re.search(r"^# (.+)$", doc.group(1), re.MULTILINE) if doc else None
    return PREFIX.sub("", title.group(1).strip()).replace("|", "\\|") if title else ""


def about(source: str) -> str:
    """The first sentence of a Quint model's header comment (its leading `//` lines, up to the
    first blank one), without the library's name, with a table cell's delimiter escaped."""
    lines: list[str] = []
    for line in source.splitlines():
        if not line.startswith("//"):
            break
        if text := line.removeprefix("//").strip():
            lines.append(text)
        elif lines:
            break
    first = re.split(r"\.(?:\s|$)", " ".join(lines), maxsplit=1)[0]
    return PREFIX.sub("", first).replace("|", "\\|")


def rungs(ladder: str) -> dict[str, str]:
    """Each numbered rung's text, by its number: from its `## N.` heading to the next `## `
    heading outside a fenced block. The sketched ladder holds none; `layout_gaps` fails one left
    behind."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    fence = ""  # the open fence's run of characters, or "" outside one
    for line in ladder.splitlines():
        if m := FENCE.match(line):
            run, rest = m.groups()
            if not fence:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                fence = ""  # a closing fence: the opening's character, as long, nothing after
        elif not fence and line.startswith("## "):
            m = re.match(r"## (\d+)\. ", line)
            current = sections.setdefault(m.group(1), []) if m else None
            continue
        if current is not None:
            current.append(line)
    return {n: "\n".join(lines) for n, lines in sections.items()}


def cited(text: str, resolve: Callable[[str], str | None]) -> set[str]:
    """The repo paths of the `.lean` and `.qnt` files a text cites, each resolved as the docs gate
    does."""
    files = (m.group(1) for m in BACKTICK_RE.finditer(text))
    paths = (resolve(f) for f in files if FORMAL_FILE_RE.fullmatch(f))
    return {p for p in paths if p is not None}


def credits_of(
    sections: dict[str, str], resolve: Callable[[str], str | None]
) -> dict[str, list[str]]:
    """The sections citing each file, by its repo path, in the sections' order."""
    by: dict[str, list[str]] = {}
    for n, text in sections.items():
        for path in cited(text, resolve):
            by.setdefault(path, []).append(n)
    return by


def pages(directory: Path) -> dict[str, str]:
    """Each page under `directory` by its id, the file's stem, in id order; none when the
    directory is absent."""
    if not directory.is_dir():
        return {}
    return {p.stem: p.read_text() for p in sorted(directory.glob("*.md"))}


def links(page: str, within: tuple[int, int] | None = None) -> list[str]:
    """The destinations of the links a page renders, inline or by reference, in order: those
    whose block starts in the line range `within` (0-based, end exclusive), or every one."""
    found: list[str] = []
    for token in MARKDOWN.parse(page):
        if token.type != "inline" or token.map is None:
            continue
        if within is not None and not within[0] <= token.map[0] < within[1]:
            continue
        found += [str(c.attrs["href"]) for c in token.children or [] if c.type == "link_open"]
    return found


def page_id(href: str, under: str = "") -> str | None:
    """The id of a local `.md` page a link points at, under the directory `under` (`""` for a
    sibling), its fragment and a leading `./` dropped; `None` for any other link."""
    path = href.split("#", 1)[0].removeprefix("./")
    if not path.startswith(under) or not path.endswith(".md"):
        return None
    stem = path[len(under) : -len(".md")]
    return stem if ID.fullmatch(stem) else None


def linked(ladder: str, begin: str, end: str, where: str) -> list[str]:
    """The sketch ids the links between a marker pair point at, in order, with repeats."""
    _, b, e = between(ladder, begin, end, where)
    ids = (page_id(href, "sketches/") for href in links(ladder, (b + 1, e)))
    return [i for i in ids if i is not None]


def needs(sketch: str) -> list[str]:
    """The ids of the sketches a sketch's `**Needs.**` paragraph links, each once, in order."""
    tokens = MARKDOWN.parse(sketch)
    for k, token in enumerate(tokens):
        children = token.children or []
        if (
            token.type == "inline"
            and tokens[k - 1].type == "paragraph_open"
            and _opens_needs(children)
        ):
            ids = (page_id(str(c.attrs["href"])) for c in children if c.type == "link_open")
            return list(dict.fromkeys(i for i in ids if i is not None))
    return []


def _opens_needs(children: list[Token]) -> bool:
    """Whether an inline run opens with the bold label `Needs.`, empty text runs aside."""
    shown = [c for c in children if not (c.type == "text" and not c.content)]
    return (
        len(shown) >= 3
        and shown[0].type == "strong_open"
        and shown[1].type == "text"
        and shown[1].content == "Needs."
    )


def paired(
    sketches: dict[str, str], correspondence: dict[str, str], order: list[str]
) -> dict[str, str]:
    """Each sketch read with its correspondence page, by id, in the reading order and then by id;
    an id whose pages hold nothing is left out."""
    ids = list(dict.fromkeys([*order, *sorted(sketches.keys() | correspondence.keys())]))
    pairs = {i: sketches.get(i, "") + "\n" + correspondence.get(i, "") for i in ids}
    return {i: text for i, text in pairs.items() if text.strip()}


def layout_gaps(ladder: str) -> list[str]:
    """What the sketched ladder must not hold: a numbered rung, or an uncovered list beside
    `formal/coverage.md`'s."""
    found = [f"formal/README.md still holds rung {n}: move it" for n in rungs(ladder)]
    if any(line in (UNCOVERED, UNCOVERED_END) for line in ladder.split("\n")):
        found.append("formal/README.md still holds an uncovered list: formal/coverage.md has it")
    return found


def order_gaps(
    order: list[str], techniques: list[str], sketches: dict[str, str], correspondence: set[str]
) -> list[str]:
    """What breaks the rule that each sketch is read once, in the technique index, beside its
    correspondence page, after every sketch it needs. Each gap is reported once."""
    read = list(dict.fromkeys(order))
    found = [f"{i}: in the reading order twice" for i in read if order.count(i) > 1]
    found += [f"sketches/{i}.md: not in the reading order" for i in sketches if i not in read]
    found += [
        f"{i}: in the reading order, but no sketches/{i}.md" for i in read if i not in sketches
    ]
    found += [f"{i}: in no row of the technique index" for i in read if i not in techniques]
    found += [
        f"{i}: in the technique index, but not in the reading order"
        for i in dict.fromkeys(techniques)
        if i not in read
    ]
    found += [
        f"sketches/{i}.md: no correspondence/{i}.md" for i in sketches if i not in correspondence
    ]
    found += [
        f"correspondence/{i}.md: no sketches/{i}.md"
        for i in sorted(correspondence)
        if i not in sketches
    ]
    place = {i: n for n, i in enumerate(read)}
    for i, text in sketches.items():
        for need in needs(text):
            if need not in sketches:
                found.append(f"sketches/{i}.md needs {need}, which is no sketch")
            elif i in place and need in place and place[need] >= place[i]:
                found.append(
                    f"sketches/{i}.md needs {need}, which must precede it in the reading order"
                )
    return found


def lean_path(module: str) -> str:
    """A Lean module's file, under `formal/lean/`."""
    return module.replace(".", "/") + ".lean"


def lean_table(index: str, credit: dict[str, list[str]], source: dict[str, str]) -> str:
    """The Lean table's lines, markers included."""
    lines = [BEGIN, "| module | file | about | cited by |", "|---|---|---|---|"]
    for module in modules(index):
        path = lean_path(module)
        by = ", ".join(credit.get(f"formal/lean/{path}", []))
        lines.append(f"| `{module}` | `{path}` | {heading(source[module])} | {by} |")
    lines.append(END)
    return "\n".join(lines)


def quint_table(index: str, credit: dict[str, list[str]], source: dict[str, str]) -> str:
    """The Quint table's lines, markers included."""
    lines = [BEGIN, "| model | about | cited by |", "|---|---|---|"]
    for model in modules(index):
        by = ", ".join(credit.get(f"formal/quint/{model}", []))
        lines.append(f"| `{model}` | {about(source[model])} | {by} |")
    lines.append(END)
    return "\n".join(lines)


def between(text: str, begin: str, end: str, where: str) -> tuple[list[str], int, int]:
    """`text`'s lines and the indexes of its one marker pair; refused unless each marker is a line
    of its own, once, the beginning first."""
    lines = text.split("\n")
    begins = [i for i, line in enumerate(lines) if line == begin]
    ends = [i for i, line in enumerate(lines) if line == end]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        raise ValueError(f"{where} needs one marker pair, the beginning first")
    return lines, begins[0], ends[0]


def uncovered(
    page: str, resolve: Callable[[str], str | None], where: str = "formal/coverage.md"
) -> set[str]:
    """The repo paths the page lists as cited by no section; refused when a listed name resolves
    to no tracked file."""
    lines, b, e = between(page, UNCOVERED, UNCOVERED_END, f"{where}'s uncovered list")
    names = [m.group(1) for m in BACKTICK_RE.finditer("\n".join(lines[b + 1 : e]))]
    files = [f for f in names if FORMAL_FILE_RE.fullmatch(f)]
    if missing := [f for f in files if resolve(f) is None]:
        raise ValueError(f"{where}'s uncovered list names no tracked file: {missing}")
    return {path for f in files if (path := resolve(f)) is not None}


def gaps(
    paths: list[str],
    credit: dict[str, list[str]],
    listed: set[str],
    where: str = "formal/coverage.md",
) -> list[str]:
    """What breaks the rule that every file a table lists is cited by a section or listed as
    uncovered, and only one of the two."""
    found = [
        f"{p}: {UNCITED}; {UNCITED_HOW.format(where=where)}"
        for p in paths
        if p not in credit and p not in listed
    ]
    found += [
        f"{p}: {CITED_TOO.format(sections=', '.join(credit[p]))}"
        for p in paths
        if p in credit and p in listed
    ]
    found += [f"{p}: {UNTABLED}" for p in sorted(listed - set(paths))]
    return found


def rewritten(readme: str, new: str, where: str) -> str:
    """`readme` with its one marker pair, and what stands between, replaced by `new`."""
    lines, b, e = between(readme, BEGIN, END, where)
    return "\n".join([*lines[:b], new, *lines[e + 1 :]])


def main() -> int:
    ladder = LADDER.read_text()
    lean, quint = INDEX.read_text(), QUINT_INDEX.read_text()
    lean_source = {m: (LEAN / lean_path(m)).read_text() for m in modules(lean)}
    quint_source = {m: (QUINT / m).read_text() for m in modules(quint)}
    sketches, correspondence = pages(SKETCHES), pages(CORRESPONDENCE)
    where = str(COVERAGE.relative_to(REPO))
    try:
        order = linked(ladder, ORDER, ORDER_END, "formal/README.md's reading order")
        techniques = linked(
            ladder, TECHNIQUES, TECHNIQUES_END, "formal/README.md's technique index"
        )
        credit = credits_of(paired(sketches, correspondence, order), formal_file)
        tables = {
            README: lean_table(lean, credit, lean_source),
            QUINT_README: quint_table(quint, credit, quint_source),
        }
        fresh = {
            path: rewritten(path.read_text(), new, str(path.relative_to(REPO)))
            for path, new in tables.items()
        }
        uncited = uncovered(COVERAGE.read_text(), formal_file, where)
    except (ValueError, FileNotFoundError) as error:
        print(error, file=sys.stderr)
        return 1
    paths = [f"formal/lean/{lean_path(m)}" for m in modules(lean)]
    paths += [f"formal/quint/{m}" for m in modules(quint)]
    found = gaps(paths, credit, uncited, where)
    found += layout_gaps(ladder)
    found += order_gaps(order, techniques, sketches, set(correspondence))
    for gap in found:
        print(gap, file=sys.stderr)
    if "--check" in sys.argv[1:]:
        stale = [path for path, text in fresh.items() if text != path.read_text()]
        for path in stale:
            name = path.relative_to(REPO)
            print(f"{name}'s module table is stale: run just formal-modules", file=sys.stderr)
        return 1 if stale or found else 0
    for path, text in fresh.items():
        path.write_text(text)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
