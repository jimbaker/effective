"""`effective.command.run`: what a command returns decides what is written, where, and the exit."""

import contextlib
import io
import json
import re
import sys
from typing import Literal

import pytest
from pydantic import BaseModel, RootModel

from effective.command import FORMAT_VARIABLE, Records, Refusal, Report, run
from effective.markdown import table


class Found(BaseModel):
    name: str
    hosts: list[str]


NAME = "a_b"
RENDERED = table(["policy"], [["x|y"]])


@pytest.mark.parametrize(
    ("returned", "code", "out", "err"),
    [
        (0, 0, "", ""),
        (3, 3, "", ""),
        (None, 0, "", ""),
        (Report(t"**{NAME}**"), 0, "**a\\_b**\n", ""),
        (Report(RENDERED), 0, RENDERED + "\n", ""),
        (Report(t"partial", code=1), 1, "partial\n", ""),
        (Refusal(t"no {NAME}"), 2, "", "no a\\_b\n"),
        (Refusal(RENDERED, code=64), 64, "", RENDERED + "\n"),
        (Refusal("name a **store**"), 2, "", "name a **store**\n"),
        (
            Found(name=NAME, hosts=["a|b"]),
            0,
            Found(name=NAME, hosts=["a|b"]).model_dump_json(indent=2) + "\n",
            "",
        ),
    ],
    ids=[
        "zero",
        "an exit code",
        "nothing",
        "a template",
        "a table",
        "a report with its code",
        "a refusal",
        "a refusal with its code",
        "a refusal written as a literal, its markup as written",
        "a model, as its JSON",
    ],
)
def test_a_command_returns_what_run_writes_and_exits_with(capsys, returned, code, out, err):
    assert run(lambda argv: returned, []) == code
    assert capsys.readouterr() == (out, err)


def test_the_command_is_given_the_arguments(capsys):
    assert run(lambda argv: Report(t"{' '.join(argv)}"), ["a", "b"]) == 0
    assert capsys.readouterr().out == "a b\n"


class Host(BaseModel):
    kind: Literal["host"] = "host"
    name: str
    agrees: bool
    quotes: list[str]


HOSTS = [
    Host(name="a.example", agrees=True, quotes=["1998"]),
    Host(name="b|c", agrees=False, quotes=[]),
]


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def written(monkeypatch, found, *, tty=False, env=None) -> str:
    stream = Terminal() if tty else io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    if env is None:
        monkeypatch.delenv(FORMAT_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(FORMAT_VARIABLE, env)
    assert run(lambda argv: found, []) == 0
    return stream.getvalue()


def jsonl(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines()]


def md_rows(text: str) -> list[list[str]]:
    lines = [line for line in text.splitlines() if line.startswith("|")]
    return [[cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]] for line in lines[2:]]


DUMPED = [host.model_dump(mode="json") for host in HOSTS]


@pytest.mark.parametrize(
    ("found", "env", "read", "expected"),
    [
        (Records(HOSTS), None, jsonl, DUMPED),
        (Records(HOSTS[0]), None, json.loads, DUMPED[0]),
        (Records(HOSTS, format="json"), None, json.loads, DUMPED),
        (Records(HOSTS[0], format="jsonl"), None, jsonl, DUMPED[:1]),
        (Records(HOSTS), "json", json.loads, DUMPED),
        (Records(HOSTS, format="jsonl"), "md", jsonl, DUMPED),
        (Records([]), None, jsonl, []),
    ],
    ids=[
        "a list to a pipe, as lines",
        "one record to a pipe, as JSON",
        "a list, as the command chose",
        "one record, as the command chose",
        "a list, as the environment chose",
        "the command's choice over the environment's",
        "nothing found, as no lines",
    ],
)
def test_records_reach_a_pipe_as_data(monkeypatch, found, env, read, expected):
    assert read(written(monkeypatch, found, env=env)) == expected


def test_records_as_markdown_are_a_table_with_a_column_a_field():
    text = written_md(Records(HOSTS))
    assert md_rows(text) == [
        ["host", "a.example", "true", '`["1998"]`'],
        ["host", "b\\|c", "false", "`[]`"],
    ]


def test_one_record_as_markdown_is_a_table_of_its_fields():
    assert md_rows(written_md(Records(HOSTS[0]))) == [
        ["kind", "host"],
        ["name", "a.example"],
        ["agrees", "true"],
        ["quotes", '`["1998"]`'],
    ]


def written_md(found: Records) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert run(lambda argv: Records(found.found, format="md"), []) == 0
    return out.getvalue()


@pytest.mark.parametrize(
    "found", [Records(HOSTS), Records(HOSTS[0])], ids=["a list", "one record"]
)
def test_records_reach_a_terminal_as_markdown_with_every_value(monkeypatch, found):
    text = written(monkeypatch, found, tty=True)
    assert all(value in text for value in ("a.example", "1998"))
    assert not text.lstrip().startswith(("{", "["))


@pytest.mark.parametrize(
    ("tty", "format", "outlined"),
    [(True, None, True), (False, "md", True), (False, None, False), (True, "jsonl", False)],
    ids=["a terminal", "markdown to a pipe", "a pipe", "lines of JSON to a terminal"],
)
def test_records_with_an_outline_give_it_to_a_person_and_their_data_to_a_program(
    monkeypatch, tty, format, outlined
):
    text = written(monkeypatch, Records(HOSTS, format, outline=t"**two hosts**"), tty=tty)
    assert ("two hosts" in text, "a.example" in text) == (outlined, not outlined)


def test_a_format_the_environment_names_that_no_command_writes_is_refused(monkeypatch, capsys):
    monkeypatch.setenv(FORMAT_VARIABLE, "yaml")
    assert run(lambda argv: Records(HOSTS), []) == 2
    assert FORMAT_VARIABLE in capsys.readouterr().err


@pytest.mark.parametrize(
    ("env", "code", "out"),
    [(None, 1, DUMPED), ("yaml", 2, [])],
    ids=["records written", "no format writes them"],
)
def test_a_refusal_after_records_reaches_stderr_whatever_becomes_of_them(
    monkeypatch, capsys, env, code, out
):
    if env is not None:
        monkeypatch.setenv(FORMAT_VARIABLE, env)
    partway = Records(HOSTS, refused=Refusal(t"refused partway", code=1))
    assert run(lambda argv: partway, []) == code
    said = capsys.readouterr()
    assert (jsonl(said.out), "refused partway" in said.err) == (out, True)


class Measured(BaseModel):
    kind: Literal["measured"] = "measured"
    value: float


def strict(text: str) -> object:
    """JSON as a strict reader takes it: `NaN` and `Infinity` are refused."""

    def refused(constant: str) -> object:
        raise ValueError(constant)

    return json.loads(text, parse_constant=refused)


@pytest.mark.parametrize("format", ["json", "jsonl"])
def test_a_list_of_records_is_the_json_each_record_writes_alone(monkeypatch, format):
    found = [Measured(value=float("nan")), Measured(value=1.5)]
    alone = [strict(written(monkeypatch, Records(one, format="json"))) for one in found]
    together = written(monkeypatch, Records(found, format=format))
    read = (
        strict(together) if format == "json" else [strict(line) for line in together.splitlines()]
    )
    assert read == alone


@pytest.mark.parametrize(
    ("found", "rows"),
    [
        (Records(RootModel[int](3), format="md"), [["value", "3"]]),
        (Records(RootModel[list[int]]([1, 2]), format="md"), [["value", "`[1, 2]`"]]),
        (Records([RootModel[int](3), RootModel[int](4)], format="md"), [["3"], ["4"]]),
    ],
    ids=["a number", "a list", "a list of numbers"],
)
def test_a_model_whose_json_is_no_object_is_a_table_of_its_value(found, rows):
    assert md_rows(written_md(found)) == rows


def test_a_refusal_admits_a_literal_and_refuses_text_flattened_from_a_value():
    """The type checker states this half: a literal is markup the author wrote, and text built
    from a value carries no holes for the processor to escape, so it must come as a template."""
    name = str(NAME)
    Refusal("no store named")
    Refusal(t"no store named {name}")
    Refusal(f"no store named {name}")  # ty: ignore[invalid-argument-type]
    Refusal("no store named " + name)  # ty: ignore[invalid-argument-type]
