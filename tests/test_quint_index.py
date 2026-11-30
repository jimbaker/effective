"""The Quint declaration index reads names from quint's IR, in the shapes `quint parse` writes,
and credits each to the file its source map gives it."""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import quint_index as qi  # noqa: E402

# `main.qnt` as `quint parse` writes it after `import dep.exposed from "./dep"`: its own module
# (a var, a record type, a sum type, a design record literal whose value is a name-shaped
# string, a def over a type variable `a`, which quint writes as a `var` node of its type) and the
# module it imports, whose ids the source map gives to `dep.qnt`.
MAIN = {
    "id": 10,
    "name": "main",
    "declarations": [
        {"id": 11, "kind": "var", "name": "spent", "typeAnnotation": {"id": 12, "kind": "int"}},
        {
            "id": 13,
            "kind": "typedef",
            "name": "Op",
            "type": {"id": 14, "kind": "rec", "fields": {"fields": [{"fieldName": "cost"}]}},
        },
        {
            "id": 15,
            "kind": "typedef",
            "name": "Phase",
            "type": {"id": 16, "kind": "sum", "fields": {"fields": [{"fieldName": "Idle"}]}},
        },
        {
            "id": 17,
            "kind": "def",
            "name": "design",
            "expr": {
                "id": 18,
                "kind": "app",
                "opcode": "Rec",
                "args": [
                    {"id": 19, "kind": "str", "value": "takeBack"},
                    {"id": 20, "kind": "str", "value": "@@ notAName"},
                ],
            },
        },
        {
            "id": 21,
            "kind": "def",
            "name": "noDuplicates",
            "typeAnnotation": {
                "id": 22,
                "kind": "oper",
                "args": [
                    {"id": 23, "kind": "list", "elem": {"id": 24, "kind": "var", "name": "a"}}
                ],
            },
        },
    ],
}
DEP = {
    "id": 1,
    "name": "dep",
    "declarations": [
        {"id": 2, "kind": "def", "name": "exposed"},
        {"id": 3, "kind": "def", "name": "remote"},
    ],
}
SOURCE_MAP = {
    "sourceIndex": {"0": "/spec/main.qnt", "1": "/spec/dep.qnt"},
    "map": {str(i): [1 if i < 10 else 0, {}, {}] for i in range(1, 25)},
}


def test_a_model_is_credited_with_its_own_declarations_fields_and_variants() -> None:
    parsed = [{"file": "main.qnt", "ir": {"modules": [DEP, MAIN]}, "map": SOURCE_MAP}]
    assert qi.index(parsed) == [
        "main.qnt Idle",
        "main.qnt Op",
        "main.qnt Phase",
        "main.qnt cost",
        "main.qnt design",
        "main.qnt noDuplicates",
        "main.qnt spent",
        "main.qnt takeBack",
    ]


def _failing_parse(host: bool) -> list[dict]:
    raise qi.subprocess.CalledProcessError(1, ["quint", "parse"], stderr="parse error")


@pytest.mark.parametrize(
    "parse",
    [_failing_parse, lambda host: []],
    ids=["quint parse fails", "the parse declares nothing"],
)
def test_writing_the_index_keeps_the_file_when_no_index_was_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parse
) -> None:
    out = tmp_path / "declarations.txt"
    out.write_text("main.qnt spent\n")
    monkeypatch.setattr(qi, "parse_all", parse)

    assert qi.main(["--write", str(out)]) == 1
    assert out.read_text() == "main.qnt spent\n"


def test_writing_the_index_replaces_the_file_with_the_built_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "declarations.txt"
    out.write_text("stale.qnt gone\n")
    monkeypatch.setattr(qi, "index", lambda parsed: ["main.qnt spent", "main.qnt total"])
    monkeypatch.setattr(qi, "parse_all", lambda host: [])

    assert qi.main(["--write", str(out)]) == 0
    assert out.read_text() == "main.qnt spent\nmain.qnt total\n"


def test_a_write_that_fails_leaves_the_index_and_no_temporary_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "declarations.txt"
    out.write_text("main.qnt spent\n")

    class Full:
        def __init__(self, fd: int, mode: str) -> None:
            qi.os.close(fd)

        def __enter__(self) -> Full:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def write(self, text: str) -> int:
            raise OSError("no space left on device")

    monkeypatch.setattr(qi.os, "fdopen", Full)

    with pytest.raises(OSError, match="no space"):
        qi.write(out, ["main.qnt total"])

    assert sorted(p.name for p in tmp_path.iterdir()) == ["declarations.txt"]
    assert out.read_text() == "main.qnt spent\n"
