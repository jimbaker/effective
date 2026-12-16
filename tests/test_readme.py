"""Pins for the README and the docs pages: each Python, YAML, or shell block that names a source
is lines from it, and every Python block names one; every output block is what its example prints;
and every console block is what its commands print.

A block names its source in the comment above its fence, `<!-- source: examples/x.py -->`. A line
that is only `...` stands for lines elided; each run of lines between them is a contiguous slice of
that file, and the runs come in order.
"""

import contextlib
import io
import re
import runpy
import shlex
from pathlib import Path

import pytest
from _steps import called_name, placed_step

from examples.agentfirm import operate as firm
from examples.agentfirm.deployment import CONFIG
from examples.deep_research import __main__ as deep_research

ROOT = Path(__file__).parent.parent
PAGES = [
    ROOT / "README.md",
    ROOT / "src" / "examples" / "agentfirm" / "README.md",
    ROOT / "src" / "examples" / "deep_research" / "README.md",
    ROOT / "docs" / "intro.md",
    ROOT / "docs" / "first-workflow.md",
    ROOT / "docs" / "effective-101.md",
    ROOT / "docs" / "operating.md",
    ROOT / "wiki" / "concepts" / "rosetta.md",
    ROOT / "wiki" / "concepts" / "testing.md",
]
BLOCK_RE = re.compile(r"<!-- source: (\S+) -->\n```(?:python|yaml|sh)\n(.*?)```", re.S)
NAMED_PYTHON_RE = re.compile(r"<!-- source: \S+ -->\n```python\n")


def blocks(page: Path) -> list[tuple[str, str]]:
    return BLOCK_RE.findall(page.read_text(encoding="utf-8"))


def runs(block: str) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for line in block.splitlines():
        if line.strip() == "...":
            out.append([])
        else:
            out[-1].append(line.rstrip())
    return [run for run in out if run]


def slices_in_order(shown: list[list[str]], source: list[str]) -> bool:
    start = 0
    for run in shown:
        found = next(
            (
                i
                for i in range(start, len(source) - len(run) + 1)
                if source[i : i + len(run)] == run
            ),
            None,
        )
        if found is None:
            return False
        start = found + len(run)
    return True


def run(example: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.syspath_prepend(str(ROOT / "examples"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        runpy.run_path(str(ROOT / "examples" / example), run_name="__main__")
    return out.getvalue()


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_every_python_block_names_its_source(page: Path):
    text = page.read_text(encoding="utf-8")
    assert text.count("```python\n") == len(NAMED_PYTHON_RE.findall(text)) > 0


@pytest.mark.parametrize(
    ("page", "source", "block"),
    [(page, source, block) for page in PAGES for source, block in blocks(page)],
    ids=lambda v: v.name if isinstance(v, Path) else v if v.endswith(".py") else "",
)
def test_each_block_is_its_source_in_order(page: Path, source: str, block: str):
    lines = [line.rstrip() for line in (ROOT / source).read_text(encoding="utf-8").splitlines()]
    assert slices_in_order(runs(block), lines), (
        f"{page.name}: the block from {source} has drifted from it"
    )


def test_the_toy_loop_alternates_reason_and_act(monkeypatch: pytest.MonkeyPatch):
    printed = run("react_toy.py", monkeypatch).splitlines()
    assert [line.split("(", 1)[0] for line in printed] == ["Reason", "Act", "Reason"]
    assert "observation='sent a door code for 13:00 to 14:00'" in printed[2]


THERMOSTAT = called_name("thermostat")


def test_the_audit_layer_sees_each_op_before_and_after(monkeypatch: pytest.MonkeyPatch):
    printed = run("hooks_as_layers.py", monkeypatch).splitlines()
    assert printed == [
        "before a call: setpoint",
        "after a call:  setpoint -> {'celsius': 22}",
        f"before a call: {THERMOSTAT}",
        f"after a call:  {THERMOSTAT} -> set to 22.0°C",
        "before a call: AppendLedgerRow",
        "after a call:  AppendLedgerRow -> "
        "{'kind': 'setpoint', 'celsius': 22.0, 'event_id': 'setpoint:r1'}",
        "result: 22.0",
    ]


def test_the_ported_module_answers_replays_and_refuses_a_stray_citation(
    monkeypatch: pytest.MonkeyPatch,
):
    printed = run("port_dspy_module.py", monkeypatch).splitlines()
    assert printed == [
        "forward:   GenerateAnswer(reasoning='passage 1 names the essay', "
        "answer='The Nature of the Firm', citation=1) via step;tool:search "
        + placed_step("respond", "llm"),
        "replay:    True with no search and no model",
        "guardrail: Repair(reason='cite a passage by its number')",
    ]


def test_a_dropped_line_is_drift():
    source = ["def f():", "    a = 1", "    b = 2", "    return a + b"]
    assert slices_in_order(runs("def f():\n    a = 1\n...\n    return a + b\n"), source)
    assert not slices_in_order(runs("def f():\n    b = 2\n"), source)
    assert not slices_in_order(runs("    return a + b\n...\ndef f():\n"), source)


OUTPUT_RE = re.compile(r"<!-- output: (\S+)#(\w+) -->\n(.*?)\n<!-- /output -->", re.S)
FENCED_RE = re.compile(r"```\w*\n(.*)\n```", re.S)


def printed_sections(example: str, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """What an example printed, by the section each `== name ==` line opens."""
    found = re.findall(r"== (\w+) ==\n(.*?)(?=\n== |\Z)", run(example, monkeypatch), re.S)
    return {name: body.rstrip("\n") for name, body in found}


def shown_outputs() -> list[tuple[str, str, str, str]]:
    """Every output block on every page: the page, the example, the section and the text."""
    return [
        (page.name, source, name, match.group(1) if (match := FENCED_RE.fullmatch(body)) else body)
        for page in PAGES
        for source, name, body in OUTPUT_RE.findall(page.read_text(encoding="utf-8"))
    ]


def test_each_output_block_is_what_its_example_prints(monkeypatch: pytest.MonkeyPatch):
    """Each block on each page, against what its example prints; and every section an example
    prints is shown somewhere."""
    shown = shown_outputs()
    examples = {source.removeprefix("examples/") for _, source, _, _ in shown}
    printed = {example: printed_sections(example, monkeypatch) for example in examples}
    assert [(page, source, name, text) for page, source, name, text in shown] == [
        (page, source, name, printed[source.removeprefix("examples/")][name])
        for page, source, name, _ in shown
    ]
    assert {example: set(sections) for example, sections in printed.items()} == {
        example: {name for _, source, name, _ in shown if source == f"examples/{example}"}
        for example in examples
    }


WIDEST = 44
"""The most characters on one line of a label in the run's drawing: a proxy for a column that
fits a screen. The output check compares the drawing's text with what the example prints, which
says nothing about its size."""


def test_no_line_of_the_runs_drawing_is_wider_than_the_widest_allowed():
    (drawing,) = [text for _, _, name, text in shown_outputs() if name == "run"]
    labels = re.findall(r'\["(.*?)"\]', drawing)
    assert labels
    widths = {line: len(line) for label in labels for line in label.split("<br/>")}
    assert max(widths.values()) <= WIDEST, widths


def test_an_output_block_that_drifts_is_found():
    page = "<!-- output: examples/x.py#a -->\n```text\nsaid\n```\n<!-- /output -->"
    ((source, name, body),) = OUTPUT_RE.findall(page)
    fenced = FENCED_RE.fullmatch(body)
    assert fenced is not None
    assert (source, name, fenced.group(1)) == ("examples/x.py", "a", "said")


COMMANDS = {"deep-research": deep_research.main, "firm": firm.main}
"""Each command a page shows running, by its name, and the function its script calls."""

CONSOLE_RE = re.compile(r"^```console\n(.*?)^```$", re.M | re.S)
OPENED_RE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})[ \t]*console\b.*$", re.M)
SAID_RE = re.compile(r"^\$ (.*)\n((?:(?!\$ ).*\n)*)", re.M)


def shown_commands(text: str) -> list[tuple[str, str]]:
    """Each command in a console block of `text` and the lines shown under it. A console fence
    opens at the line's start and closes on a line of its own, and a block is commands and what
    each printed, from its first line to its last."""
    blocks = CONSOLE_RE.findall(text)
    assert OPENED_RE.findall(text) == ["```console"] * len(blocks)
    assert all("".join(m.group(0) for m in SAID_RE.finditer(b)) == b for b in blocks)
    return [said for block in blocks for said in SAID_RE.findall(block)]


def said(line: str) -> str:
    """What a command line prints, run in this process: `uv run` names the same script. It
    prints nothing to stderr, which a console block would not show."""
    name, *argv = shlex.split(line.removeprefix("uv run "))
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        assert COMMANDS[name](argv) == 0
    assert err.getvalue() == ""
    return out.getvalue()


def test_each_console_block_is_what_its_commands_print(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv(CONFIG, raising=False)  # the firm's own deployment, as a reader runs it
    shown = [(page.name, *said) for page in PAGES for said in shown_commands(page.read_text())]
    assert shown
    assert shown == [(page, line, said(line)) for page, line, _ in shown]


@pytest.mark.parametrize(
    "block",
    [
        "```console\n$ deep-research\n```console\n",
        "~~~console\n$ deep-research\n~~~\n",
        "  ```console\n  $ deep-research\n  ```\n",
        "```console\nforged\n$ deep-research\n```\n",
    ],
    ids=["unclosed", "tildes", "indented", "before the first command"],
)
def test_a_console_block_the_check_cannot_read_is_refused(block: str):
    with pytest.raises(AssertionError):
        shown_commands(block)


def test_a_command_whose_output_drifts_is_found():
    ((line, printed),) = shown_commands("```console\n$ deep-research\nforged ``` text\n```\n")
    assert (line, printed) == ("deep-research", "forged ``` text\n")
    assert said(line) != printed
