"""The flatten gate: text assembled from a value, and text written past `effective.command`."""

import pathlib

import pytest

from effective.sweeps import flatten as flatten_sweep
from effective.sweeps import fstring as fstring_sweep


def _shapes(tmp_path: pathlib.Path, source: str) -> list[str]:
    path = tmp_path / "module.py"
    path.write_text(source)
    return [shape for _, _, shape, _, _ in flatten_sweep.findings([str(path)])]


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("source", "shape"),
    [
        ('def f(x):\n    return str(x) + "/"\n', "concat"),
        ('def f(x, y):\n    return "[" + str(x) + ", " + str(y) + "]"\n', "concat"),
        ('def f(s):\n    s += "\\n"\n    return s\n', "concat"),
        ('def f(a, b):\n    return " ".join([a, str(b)])\n', "join"),
        ('def f(xs):\n    return ", ".join(str(x) for x in xs)\n', "join"),
        ('def f(xs):\n    return "".join(map(str, xs))\n', "join"),
        ('def f(x):\n    return "%s" % x\n', "percent"),
        ('def f(x):\n    return "%s-%s" % (x, 1)\n', "percent"),
        ('def f(x):\n    return "{}".format(x)\n', "format"),
        ('def f(x):\n    return str.format("{}", x)\n', "format"),
        ('def f(m):\n    return "{a}".format_map(m)\n', "format"),
        ("def f(x):\n    print(x)\n", "print"),
        ('import sys\n\ndef f(x):\n    print("a", x, file=sys.stderr)\n', "print"),
        ("def f(xs):\n    list(map(print, xs))\n", "print"),
        ("import builtins\n\ndef f(x):\n    builtins.print(x)\n", "print"),
        ("import sys\n\ndef f(x):\n    sys.stdout.write(x)\n", "write"),
        ("import sys as s\n\ndef f(x):\n    s.stderr.write(x)\n", "write"),
        ("from sys import stdout as out\n\ndef f(x):\n    out.write(x)\n", "write"),
        (
            "from effective.markdown import Markdown\n\ndef f(x):\n    return Markdown(x)\n",
            "markdown",
        ),
        (
            "from effective import markdown\n\ndef f(x):\n    return markdown.Markdown(x)\n",
            "markdown",
        ),
    ],
    ids=[
        "str(x) plus a literal",
        "a bracketed pair",
        "a literal added in place",
        "a join over a display",
        "a join over a generator",
        "a join over a map",
        "percent over a value",
        "percent over a tuple holding a value",
        "format on a literal",
        "str.format",
        "format_map",
        "print",
        "print to stderr",
        "print passed",
        "builtins.print",
        "sys.stdout.write",
        "an aliased sys",
        "an imported stream",
        "a str marked rendered",
        "a str marked rendered through the module",
    ],
)
def test_each_way_around_the_rule_is_counted(tmp_path, source, shape):
    assert _shapes(tmp_path, source) == [shape]


@pytest.mark.parametrize(
    "source",
    [
        'def f():\n    return "a" + "b"\n',
        "def f(x, y):\n    return x + y\n",
        'def f(x):\n    return "a" + f"{x}"\n',
        'def f(a, b):\n    return " ".join([f"{a}", f"{b}"])\n',
        'def f(lines):\n    return "\\n".join(lines)\n',
        'def f(rows):\n    return "\\n".join(render(r) for r in rows)\n',
        'def f():\n    return " ".join(["a", "b"])\n',
        'def f():\n    return "%d" % 3\n',
        'def f():\n    return "{}".format("x")\n',
        "def f(a, b):\n    return a % b\n",
        'def f(p):\n    return p / "x"\n',
        'def f(x):\n    return b"x" + x\n',
        "def print(*a):\n    pass\n\ndef f(x):\n    print(x)\n",
        "def f(out, x):\n    out.write(x)\n",
        'def f(rows):\n    return "\\n".join(map(render, rows))\n',
        'def f(x, y):\n    return "a" + f"{x}" + y\n',
        'def f(a, b):\n    return " ".join([f"{a}", b])\n',
        "import textual.widgets.markdown as w\n\ndef f(x):\n    return w.markdown.Markdown(x)\n",
        "from textual.widgets import Markdown\n\ndef f(x):\n    return Markdown(x)\n",
    ],
    ids=[
        "literals only",
        "no literal",
        "an f-string, the f-string sweep's",
        "joined f-strings, the f-string sweep's",
        "a join by name",
        "a join over a renderer's calls",
        "a join over literals",
        "percent over a literal",
        "format over a literal",
        "a modulo",
        "a path",
        "bytes",
        "print shadowed",
        "a stream handed in",
        "a join over a renderer mapped",
        "a chain holding an f-string, the f-string sweep's",
        "a display holding an f-string, the f-string sweep's",
        "another library's Markdown through its module",
        "another library's Markdown",
    ],
)
def test_what_the_rule_leaves_alone(tmp_path, source):
    assert _shapes(tmp_path, source) == []


POSITIONS = """
from effective.gates import TableMismatch


class Refused(TableMismatch):
    def __str__(self):
        print(self.missing)
        return "missing " + ", ".join(str(m) for m in self.missing)


def render(x):
    return "<" + str(x) + ">"


def refuse(x):
    raise ValueError("no " + str(x))
"""


def test_assembly_is_allowed_where_an_f_string_is_and_output_nowhere(tmp_path, monkeypatch):
    """An exception derived from one of effective's says itself, and a designated renderer
    renders, each by assembling text; neither may print, and a raise's message is a finding."""
    path = tmp_path / "positions.py"
    path.write_text(POSITIONS)
    monkeypatch.setattr(fstring_sweep, "DESIGNATED", frozenset({(str(path), "render")}))

    found = [
        (line, shape, reason) for _, line, shape, _, reason in flatten_sweep.findings([str(path)])
    ]

    assert sorted(found) == [
        (7, "print", flatten_sweep.OUTPUT),
        (16, "concat", fstring_sweep.RAISE),
    ]


def _sweep(*argv: str) -> int:
    return flatten_sweep.main([*argv, "src"])


TWO_SITES = 'def f(x, y):\n    print(x)\n    return str(x) + "/" + str(y)\n'


@pytest.fixture
def tree(tmp_path, monkeypatch) -> pathlib.Path:
    """A scratch tree holding one module, its two sites counted in the baseline."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "scripts").mkdir()
    module = tmp_path / "src" / "my_report.py"
    module.parent.mkdir()
    module.write_text(TWO_SITES)
    assert _sweep("--init-baseline") == 0
    return module


def test_the_baseline_counts_each_site_by_its_path_shape_and_statics(tree):
    assert flatten_sweep.load_baseline() == {
        ("src/my_report.py", "print", ""): (flatten_sweep.OUTPUT, 1),
        ("src/my_report.py", "concat", "/"): ("url -> no processor yet", 1),
    }


@pytest.mark.parametrize(
    ("edit", "code"),
    [
        (lambda s: "\n\n" + s, 0),
        (lambda s: s.replace("print(x)", "print(x)\n    print(y)"), 1),
        (lambda s: s.replace("    print(x)\n", ""), 1),
        (lambda s: s.replace('"/"', '"-"'), 1),
    ],
    ids=["a line moved", "a site added", "a site removed", "a site respelled"],
)
def test_the_gate_fails_on_growth_and_on_an_entry_nothing_reproduces(tree, edit, code):
    tree.write_text(edit(TWO_SITES))
    assert _sweep("--gate") == code


def test_a_rewritten_baseline_keeps_the_reason_written_for_an_entry(tree):
    baseline = pathlib.Path(flatten_sweep.BASELINE)
    baseline.write_text(baseline.read_text().replace("url -> no processor yet", "reviewed"))
    tree.write_text(TWO_SITES.replace("    print(x)\n", ""))

    assert _sweep("--init-baseline") == 0

    assert flatten_sweep.load_baseline() == {("src/my_report.py", "concat", "/"): ("reviewed", 1)}
    assert _sweep("--gate") == 0


def test_a_failing_gate_reports_each_site_and_its_reason(tree, capsys):
    tree.write_text(TWO_SITES.replace("print(x)", "print(x)\n    print(y)"))
    assert _sweep("--gate") == 1
    rows = [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("|")
    ]
    assert [
        "`src/my_report.py`",
        "print",
        "`''`",
        f"`{flatten_sweep.OUTPUT}`",
        "1",
        "2",
        "new",
    ] in rows
