"""`effective.command.run`: what a command returns decides what is written, where, and the exit."""

import pytest
from pydantic import BaseModel

from effective.command import Refusal, Report, run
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
        "a model, as its JSON",
    ],
)
def test_a_command_returns_what_run_writes_and_exits_with(capsys, returned, code, out, err):
    assert run(lambda argv: returned, []) == code
    assert capsys.readouterr() == (out, err)


def test_the_command_is_given_the_arguments(capsys):
    assert run(lambda argv: Report(t"{' '.join(argv)}"), ["a", "b"]) == 0
    assert capsys.readouterr().out == "a b\n"
