"""`scripts/formal_teeth.py`: each invariant a check verifies has a tooth, or a listed reason."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import formal_teeth as ft

MODEL = """
module m {
  val a: bool = x > 0
  // val hidden: bool = commented and out
  val b: bool = all {
    y,
    z,
  }
  val y: bool = x < 9
  val z: bool = x != 4
  val ab: bool = a and b
  invariant safe: bool = ab and c
  val c: bool = not(a) or x == 1
  def step(n: int): bool = {
    val local = n > 0
    local and a
  }
  invariant alone: bool = x >= 0
}

module m_small {
  import m(N = 1).*
}

module other {
  invariant elsewhere: bool = x == 0
}
"""


@pytest.mark.parametrize(
    ("body", "parts"),
    [
        ("a and b", ["a", "b"]),
        ("all { a, b, }", ["a", "b"]),
        ("not(a) or b", None),
        ("x > 0", None),
        ("a", None),
        ("all { a, x > 0 }", None),
    ],
    ids=["and", "all", "or", "comparison", "one-name", "all-of-an-expression"],
)
def test_a_definition_conjoins_names_only_when_every_part_is_a_name(body, parts):
    assert ft.conjuncts(body) == parts


def test_an_invariant_is_read_down_to_the_properties_it_conjoins():
    defs = ft.definitions(ft.modules(MODEL)["m"])
    assert ft.leaves("safe", defs) == {"a", "y", "z", "c"}
    assert "hidden" not in defs
    assert "local" not in defs
    assert defs["step"] == "{ val local = n > 0 local and a }"


@pytest.mark.parametrize(
    ("entry", "claims"),
    [
        ("verify m.qnt --backend=tlc", {"a", "y", "z", "c", "alone"}),
        ("verify m.qnt --main=m_small --backend=tlc", {"a", "y", "z", "c", "alone"}),
        ("verify m.qnt --main=other --backend=tlc", {"elsewhere"}),
        ("verify m.qnt --invariant=ab,alone --backend=tlc", {"a", "y", "z", "alone"}),
        ("verify m.qnt --temporal=live --backend=tlc", {"a", "y", "z", "c", "alone"}),
    ],
    ids=["the-files-module", "an-importing-module", "another-module", "named", "temporal"],
)
def test_a_check_claims_its_named_invariants_or_its_main_modules(entry, claims):
    assert ft.claimed([entry], {"m.qnt": MODEL}) == {"m.qnt": claims}


def test_a_check_with_no_main_verifies_the_files_only_module():
    only = "module actual {\n  invariant held: bool = true\n}\n"
    assert ft.claimed(["verify m.qnt --backend=tlc"], {"m.qnt": only}) == {"m.qnt": {"held"}}


@pytest.mark.parametrize(
    ("sources", "refused"),
    [
        (
            {"m.qnt": "module m {\n    invariant deep: bool = true\n}\n"},
            "other than two spaces into its own line",
        ),
        (
            {"m.qnt": "module m {\n  import other.held\n  invariant i: bool = true\n}\n"},
            "cannot follow",
        ),
        (
            {
                "m.qnt": 'module m {\n  import lib.* from "./lib"\n'
                "  invariant i: bool = true\n}\n",
                "lib.qnt": "module lib {\n  invariant theirs: bool = true\n}\n",
            },
            "brings another file's invariants",
        ),
    ],
    ids=["deeper-invariant", "named-import", "a-file-with-invariants"],
)
def test_a_layout_the_script_cannot_read_is_refused(sources, refused):
    with pytest.raises(ValueError, match=refused):
        ft.claimed(["verify m.qnt --backend=tlc"], sources)


@pytest.mark.parametrize(
    ("code", "refused"),
    [
        ("module m { invariant inline: bool = true\n}\n", "other than two spaces"),
        ("module m {\n  export other.*\n  invariant i: bool = true\n}\n", "exports"),
    ],
    ids=["inline-invariant", "export"],
)
def test_a_declaration_the_script_does_not_follow_is_refused(code, refused):
    with pytest.raises(ValueError, match=refused):
        ft.claimed(["verify m.qnt --backend=tlc"], {"m.qnt": code})


def test_an_import_is_not_transitive():
    chain = (
        "module a {\n  invariant held: bool = true\n}\n"
        "module b {\n  import a.*\n}\n"
        "module c {\n  import b.*\n  invariant own: bool = true\n}\n"
    )
    assert ft.claimed(["verify m.qnt --main=c --backend=tlc"], {"m.qnt": chain}) == {
        "m.qnt": {"own"}
    }


def test_an_import_of_a_file_with_no_invariant_is_followed_past():
    code = 'module m {\n  import common.* from "./common"\n  invariant i: bool = true\n}\n'
    sources = {"m.qnt": code, "common.qnt": "module common {\n  pure def f(x: int): int = x\n}\n"}
    assert ft.claimed(["verify m.qnt --backend=tlc"], sources) == {"m.qnt": {"i"}}


def test_a_check_that_disables_invariants_claims_none():
    entry = "verify m.qnt --observation=seen --no-invariant --backend=tlc"
    assert ft.claimed([entry], {"m.qnt": MODEL}) == {}


@pytest.mark.parametrize(
    ("entry", "refused"),
    [
        ("verify m.qnt --main=absent --backend=tlc", "which the file lacks"),
        ("verify m.qnt --main=other --invariant=safe --backend=tlc", "does not define"),
    ],
    ids=["no-such-module", "not-in-the-main-modules-scope"],
)
def test_a_check_its_file_cannot_resolve_is_refused(entry, refused):
    with pytest.raises(ValueError, match=refused):
        ft.claimed([entry], {"m.qnt": MODEL})


def test_a_tooth_counts_for_the_one_invariant_its_arguments_name():
    tooth = "m.qnt|x > 0|x >= 0|--main=m --invariant=a --backend=tlc|not --invariant=c"
    assert ft.toothed([tooth]) == {"m.qnt": {"a"}}
    assert ft.several([tooth]) == []


@pytest.mark.parametrize(
    ("arguments", "refused"),
    [
        ("--main=m --invariant=a,c --backend=tlc", "give each its own tooth"),
        ("--temporal=live --invariant=a --backend=tlc", "need not be the invariant's"),
        ("--invariant=a --no-invariant --backend=tlc", "need not be the invariant's"),
    ],
    ids=["several", "beside-a-temporal-property", "invariants-disabled"],
)
def test_a_tooth_whose_run_cannot_single_out_its_invariant_counts_for_none(arguments, refused):
    tooth = f"m.qnt|x > 0|x >= 0|{arguments}|it must break"
    assert ft.toothed([tooth]) == {}
    assert [refused in line for line in ft.several([tooth])] == [True]


@pytest.mark.parametrize(
    ("checks", "teeth"),
    [
        (["verify m.qnt --temporal liveness --backend=tlc"], []),
        (["verify m.qnt --invariants a b --backend=tlc"], []),
        ([], ["m.qnt|x|y|--invariant=a --temporal liveness|it must break"]),
        ([], ["m.qnt|x|y|--invariant=a"]),
    ],
    ids=["check-spaced-temporal", "check-invariants-flag", "tooth-spaced-temporal", "short-tooth"],
)
def test_an_argument_spelling_the_script_cannot_read_is_refused(checks, teeth):
    assert len(ft.unreadable(checks, teeth)) == 1


def test_a_temporal_tooth_naming_no_invariant_is_no_invariants_tooth():
    tooth = "m.qnt|x > 0|x >= 0|--temporal=live --no-invariant --backend=tlc|live must break"
    assert (ft.toothed([tooth]), ft.several([tooth])) == ({}, [])


def _readme(*rows: str) -> str:
    return "\n".join(
        [
            "| `m.qnt` | `outside` | not read |",
            ft.UNTOOTHED,
            "| model | invariant | disposition | reason |",
            "|---|---|---|---|",
            *rows,
            ft.UNTOOTHED_END,
        ]
    )


def test_the_list_is_read_between_its_one_marker_pair():
    readme = _readme("| `m.qnt` | `b` | settled | a reason |")
    assert ft.listed(readme) == ({("m.qnt", "b"): "settled"}, [])
    with pytest.raises(ValueError, match="one untoothed marker pair"):
        ft.listed(readme.replace(ft.UNTOOTHED_END, ""))


@pytest.mark.parametrize(
    ("rows", "wrong"),
    [
        (["| `m.qnt` | `b` | settled |  |"], "listed with no reason"),
        (["| `m.qnt` | `b` | settled | one |", "| `m.qnt` | `b` | debt | two |"], "listed twice"),
        (["| `m.qnt` | `b` | pending | a reason |"], "not debt or settled"),
        (["| `m.qnt` | `b` | pending-review | a reason |"], "not debt or settled"),
        (["| m.qnt | `b` | settled | a reason |"], "a row this script cannot read"),
        (["| `m.qnt` | `b` | settled |"], "a row this script cannot read"),
    ],
    ids=["no-reason", "twice", "unknown-disposition", "hyphenated", "bare-model", "three-cells"],
)
def test_a_row_needs_a_reason_a_disposition_and_appears_once(rows, wrong):
    _rows, found = ft.listed(_readme(*rows))
    assert [wrong in line for line in found] == [True]


@pytest.mark.parametrize(
    ("teeth", "rows", "refused"),
    [
        ({"a", "b"}, {}, []),
        ({"a"}, {("m.qnt", "b"): "settled"}, []),
        ({"a"}, {}, ["`b` is checked, and no tooth breaks it"]),
        ({"a", "b"}, {("m.qnt", "b"): "settled"}, ["listed as untoothed, and a tooth breaks it"]),
        (
            {"a", "b"},
            {("m.qnt", "gone"): "settled"},
            ["`gone` is listed as untoothed, and no check"],
        ),
        ({"a"}, {("m.qnt", "b"): "debt"}, ["was not debt when the audit began"]),
    ],
    ids=["toothed", "listed", "neither", "both", "listed-unclaimed", "new-debt"],
)
def test_a_claimed_invariant_is_toothed_or_listed_and_new_debt_is_refused(teeth, rows, refused):
    found = ft.gaps({"m.qnt": {"a", "b"}}, {"m.qnt": teeth}, rows)
    assert len(found) == len(refused)
    assert all(want in got for want, got in zip(refused, found, strict=True))
