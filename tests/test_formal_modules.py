"""The formal READMEs' module tables: a row per Lean module or Quint model its index names, its
heading, and the sections (a rung, or a sketch with its correspondence page) whose text cites its
file as the docs gate resolves a citation; the rule that each file is cited by a section or listed
as uncovered, and only one of the two; and the sketches held to their reading order."""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts import formal_modules as fm  # noqa: E402

INDEX = "A.B A.B.x\nA.B A.B.y\nA.C A.C.z\nA.D A.D.w\n"
QUINT_INDEX = "m.qnt 0\nm.qnt safe\nn.qnt x\n"
TRACKED = [
    "formal/lean/A/B.lean",
    "formal/lean/A/C.lean",
    "formal/lean/A/D.lean",
    "formal/quint/m.qnt",
    "formal/quint/n.qnt",
]
LADDER = f"""# The ladder

## Notation

`A/C.lean` in the notation, which is no rung.

## 1. First

Cites `formal/lean/A/B.lean` by path, and `A/B.lean.bak`, which is no Lean file.

## 2. Second

Cites `C.lean` by name and `lean/A/D.lean` by a longer suffix, and the model `m.qnt`.

```markdown
## 3. A heading in a fence

Cites `A/B.lean`, inside the fence, so in rung 2.
```

## Keeping the rungs true

{fm.UNCOVERED}
| `quint/n.qnt` | a model no section takes yet |
{fm.UNCOVERED_END}
"""
SOURCE = {
    "A.B": "import X\n\n/-!\n# Effective — the first module\n\nMore.\n-/\n",
    "A.C": "/-! # not a heading on this line\n# Effective: the second\n-/",
    "A.D": "/-!\n# a `p | q` heading\n-/",
}


def resolve(cited: str) -> str | None:
    """A stand-in for `link_check.formal_file` over `TRACKED`: a path, or a unique suffix."""
    suffix = cited.removeprefix("formal/")
    hits = [p for p in TRACKED if p == cited or p.endswith("/" + suffix)]
    return hits[0] if len(hits) == 1 else None


def test_each_module_is_listed_once_in_the_index_order():
    assert fm.modules(INDEX) == ["A.B", "A.C", "A.D"]


@pytest.mark.parametrize(
    ("source", "title"),
    [
        (SOURCE["A.B"], "the first module"),
        (SOURCE["A.C"], "the second"),
        ("/-!\n# Effective, rules track: secrets\n-/", "rules track: secrets"),
        ("/-!\n# Prefix codes\n-/", "Prefix codes"),
        (SOURCE["A.D"], "a `p \\| q` heading"),
        ("theorem t : True := trivial", ""),
    ],
    ids=["em-dash", "colon", "comma", "no-prefix", "a-pipe", "no-docstring"],
)
def test_a_heading_drops_the_library_name_and_escapes_a_cell_delimiter(source, title):
    assert fm.heading(source) == title


QUINT_SOURCE = {
    "m.qnt": "// Effective: a model of m. More on m.\n// still the first\n//\n// Later.\n",
    "n.qnt": "// A model of n\n// over two lines (`a.b.c`). Then more.\nmodule n {}",
}


@pytest.mark.parametrize(
    ("source", "title"),
    [
        (QUINT_SOURCE["m.qnt"], "a model of m"),
        (QUINT_SOURCE["n.qnt"], "A model of n over two lines (`a.b.c`)"),
        ("//\n// After a blank line: the first\n", "After a blank line: the first"),
        ("// a `p | q` model\n", "a `p \\| q` model"),
        ("module m {}\n// a comment after the code\n", ""),
    ],
    ids=["prefix-and-sentence", "two-lines", "leading-blank", "a-pipe", "no-header"],
)
def test_a_models_about_is_its_header_comments_first_sentence(source, title):
    assert fm.about(source) == title


def test_a_module_is_credited_to_each_rung_citing_its_path_or_a_unique_suffix():
    rows = fm.lean_table(INDEX, fm.credits_of(fm.rungs(LADDER), resolve), SOURCE).splitlines()[
        3:-1
    ]
    assert rows == [
        "| `A.B` | `A/B.lean` | the first module | 1, 2 |",
        "| `A.C` | `A/C.lean` | the second | 2 |",
        "| `A.D` | `A/D.lean` | a `p \\| q` heading | 2 |",
    ]


def test_a_model_is_credited_to_each_rung_citing_it():
    credit = fm.credits_of(fm.rungs(LADDER), resolve)
    rows = fm.quint_table(QUINT_INDEX, credit, QUINT_SOURCE).splitlines()
    assert rows[3:-1] == [
        "| `m.qnt` | a model of m | 2 |",
        "| `n.qnt` | A model of n over two lines (`a.b.c`) |  |",
    ]


def test_the_uncovered_list_is_what_its_markers_hold():
    assert fm.uncovered(LADDER, resolve) == {"formal/quint/n.qnt"}


def test_an_uncovered_name_that_resolves_to_no_file_is_refused():
    ladder = LADDER.replace("`quint/n.qnt`", "`quint/gone.qnt`")
    with pytest.raises(ValueError, match="names no tracked file"):
        fm.uncovered(ladder, resolve)


PATHS = ["formal/lean/A/B.lean", "formal/quint/m.qnt", "formal/quint/n.qnt"]


CITED = {"formal/lean/A/B.lean": ["1"], "formal/quint/m.qnt": ["2"]}
LISTED = {"formal/quint/n.qnt"}


@pytest.mark.parametrize(
    ("credit", "listed", "gaps"),
    [
        (CITED, LISTED, []),
        ({"formal/lean/A/B.lean": ["1"]}, LISTED, [f"formal/quint/m.qnt: {fm.UNCITED}"]),
        (
            {**CITED, "formal/quint/n.qnt": ["3"]},
            LISTED,
            [f"formal/quint/n.qnt: {fm.CITED_TOO.format(sections='3')}"],
        ),
        (
            CITED,
            {*LISTED, "formal/quint/gone.qnt"},
            [f"formal/quint/gone.qnt: {fm.UNTABLED}"],
        ),
    ],
    ids=["each-cited-or-listed", "neither", "both", "listed-not-tabled"],
)
def test_each_file_is_cited_or_listed_and_not_both(credit, listed, gaps):
    found = fm.gaps(PATHS, credit, listed)
    assert len(found) == len(gaps)
    assert all(g.startswith(prefix) for g, prefix in zip(found, gaps, strict=True))


@pytest.mark.parametrize(
    "fence",
    [
        "```markdown\n## 3. In a fence\n```",
        "````\n```\n## 3. In a longer fence\n```\n````",
        "~~~\n```\n## 3. In a tilde fence\n~~~",
        "```\n``` not a close\n## 3. Still fenced\n```",
    ],
    ids=["backticks", "longer-fence", "tilde-with-backticks", "close-with-text"],
)
def test_a_heading_in_a_fence_opens_no_rung(fence):
    ladder = f"## 1. First\n\n{fence}\n\n## 2. Second\n"
    assert sorted(fm.rungs(ladder)) == ["1", "2"]


def test_the_table_replaces_what_stands_between_the_markers():
    readme = f"before\n{fm.BEGIN}\nold rows\n{fm.END}\nafter\n"
    assert fm.rewritten(readme, "NEW", "README.md") == "before\nNEW\nafter\n"


@pytest.mark.parametrize(
    "readme",
    [
        f"{fm.END}\nprose\n{fm.BEGIN}\n",
        f"{fm.BEGIN}\n{fm.END}\n{fm.BEGIN}\n{fm.END}\n",
        f"{fm.BEGIN}\nno end\n",
        f"prose that names {fm.BEGIN} and {fm.END} inline\n",
    ],
    ids=["reversed", "twice", "no-end", "inline"],
)
def test_markers_out_of_order_or_not_one_pair_are_refused(readme):
    with pytest.raises(ValueError, match="one marker pair"):
        fm.rewritten(readme, "NEW", "README.md")


@pytest.fixture
def trees(tmp_path, monkeypatch):
    """A Lean tree, a Quint tree and a ladder, with the module's paths pointed at them."""
    lean, quint = tmp_path / "lean", tmp_path / "quint"
    (lean / "A").mkdir(parents=True)
    quint.mkdir()
    for module, text in SOURCE.items():
        (lean / (module.replace(".", "/") + ".lean")).write_text(text)
    for model, text in QUINT_SOURCE.items():
        (quint / model).write_text(text)
    (lean / "declarations.txt").write_text(INDEX)
    (quint / "declarations.txt").write_text(QUINT_INDEX)
    for readme in (lean / "README.md", quint / "README.md"):
        readme.write_text(f"# Models\n\n{fm.BEGIN}\n{fm.END}\n")
    (tmp_path / "README.md").write_text(LADDER)
    for name, value in [
        ("REPO", tmp_path),
        ("LEAN", lean),
        ("INDEX", lean / "declarations.txt"),
        ("README", lean / "README.md"),
        ("QUINT", quint),
        ("QUINT_INDEX", quint / "declarations.txt"),
        ("QUINT_README", quint / "README.md"),
        ("LADDER", tmp_path / "README.md"),
        ("SKETCHES", tmp_path / "sketches"),
        ("CORRESPONDENCE", tmp_path / "correspondence"),
        ("COVERAGE", tmp_path / "coverage.md"),
        ("formal_file", resolve),
    ]:
        monkeypatch.setattr(fm, name, value)
    return tmp_path


def run(monkeypatch, *args: str) -> int:
    monkeypatch.setattr(sys, "argv", ["formal_modules.py", *args])
    return fm.main()


def test_a_stale_table_fails_the_check_and_a_rewrite_fixes_it(trees, monkeypatch, capsys):
    sketched(trees)
    assert run(monkeypatch, "--check") == 1
    assert "quint/README.md's module table is stale" in capsys.readouterr().err
    assert run(monkeypatch) == 0
    assert run(monkeypatch, "--check") == 0


@pytest.mark.adversarial
def test_a_new_model_no_section_cites_and_the_list_leaves_out_fails_the_check(
    trees, monkeypatch, capsys
):
    sketched(trees)
    assert run(monkeypatch) == 0
    TRACKED.append("formal/quint/o.qnt")
    try:
        (trees / "quint" / "o.qnt").write_text("// A new model\nmodule o {}")
        (trees / "quint" / "declarations.txt").write_text(QUINT_INDEX + "o.qnt y\n")
        assert run(monkeypatch) == 1
        assert run(monkeypatch, "--check") == 1
        assert f"formal/quint/o.qnt: {fm.UNCITED}" in capsys.readouterr().err
    finally:
        TRACKED.remove("formal/quint/o.qnt")


SKETCH = {
    "base": "# A base\n\n**Needs.** Nothing.\n\nCites `C.lean`.\n",
    "next": "# Next\n\n**Needs.** [the base](base.md) and\n[itself](./base.md).\n\n"
    "A [later link](later.md) outside the paragraph.\n",
}
ORDERED = f"""# The ladder

{fm.ORDER}
| 0 | [A base](sketches/base.md) |
| 1 | [Next](./sketches/next.md) |
{fm.ORDER_END}

{fm.TECHNIQUES}
| induction | [A base](sketches/base.md), [Next](sketches/next.md) |
{fm.TECHNIQUES_END}
"""


@pytest.mark.parametrize(
    ("sketch", "ids"),
    [
        (SKETCH["next"], ["base"]),
        ("# No needs\n\nSee [x](x.md).\n", []),
        ("**Needs.** [a part](a.md#basis).\n", ["a"]),
        ("**Needs.** [a][ref].\n\n[ref]: ./a.md\n", ["a"]),
        ("**Needs.** none; `[a](a.md)` is code.\n", []),
        ("**Needs.** [a](a.md).\n# A heading [b](b.md)\n", ["a"]),
        ("Not first: **Needs.** [a](a.md).\n", []),
        ("**Needs.** [its detail](../correspondence/a.md).\n", []),
    ],
    ids=[
        "wrapped",
        "none",
        "fragment",
        "reference",
        "code-span",
        "then-a-heading",
        "not-first",
        "not-a-sketch",
    ],
)
def test_a_sketch_needs_the_sketches_its_needs_paragraph_links(sketch, ids):
    assert fm.needs(sketch) == ids


def test_the_order_and_the_index_are_the_sketches_their_markers_link():
    assert fm.linked(ORDERED, fm.ORDER, fm.ORDER_END, "order") == ["base", "next"]
    assert fm.linked(ORDERED, fm.TECHNIQUES, fm.TECHNIQUES_END, "index") == ["base", "next"]


def test_a_sketch_and_its_correspondence_page_are_one_section_in_reading_order():
    found = fm.paired(SKETCH, {"base": "Cites `m.qnt`.", "next": "", "x": ""}, ["next", "base"])
    assert list(found) == ["next", "base"]
    assert fm.credits_of(found, resolve)["formal/quint/m.qnt"] == ["base"]
    assert fm.credits_of(found, resolve)["formal/lean/A/C.lean"] == ["base"]


ORDER_IDS = ["base", "next"]
BOTH = {"base", "next"}


@pytest.mark.parametrize(
    ("order", "techniques", "sketches", "correspondence", "gap"),
    [
        (ORDER_IDS, ORDER_IDS, SKETCH, BOTH, None),
        (["base", "next", "base"], ORDER_IDS, SKETCH, BOTH, "base: in the reading order twice"),
        (
            ["next"],
            ["next"],
            {**SKETCH, "next": "# Next\n"},
            BOTH,
            "sketches/base.md: not in the",
        ),
        ([*ORDER_IDS, "gone"], [*ORDER_IDS, "gone"], SKETCH, BOTH, "gone: in the reading order, "),
        (ORDER_IDS, ["base"], SKETCH, BOTH, "next: in no row of the technique index"),
        (ORDER_IDS, [*ORDER_IDS, "x"], SKETCH, BOTH, "x: in the technique index, but not"),
        (ORDER_IDS, ORDER_IDS, SKETCH, {"base"}, "sketches/next.md: no correspondence/next.md"),
        (ORDER_IDS, ORDER_IDS, SKETCH, {*BOTH, "x"}, "correspondence/x.md: no sketches/x.md"),
        (["next", "base"], ORDER_IDS, SKETCH, BOTH, "sketches/next.md needs base, which must"),
        (
            ORDER_IDS,
            ORDER_IDS,
            {**SKETCH, "next": "**Needs.** [x](x.md).\n"},
            BOTH,
            "sketches/next.md needs x, which is no sketch",
        ),
        (["next"], ["next"], SKETCH, BOTH, "sketches/base.md: not in the reading order"),
    ],
    ids=[
        "in-order",
        "read-twice",
        "unread",
        "no-page",
        "unindexed",
        "indexed-unread",
        "no-correspondence",
        "correspondence-alone",
        "needs-a-later-sketch",
        "needs-no-sketch",
        "needs-an-unread-sketch",
    ],
)
def test_each_sketch_is_read_once_indexed_with_its_correspondence_after_what_it_needs(
    order, techniques, sketches, correspondence, gap
):
    found = fm.order_gaps(order, techniques, sketches, correspondence)
    assert [g for g in found if gap is None or g.startswith(gap)] == found
    assert bool(found) == (gap is not None)
    assert len(set(found)) == len(found), "each gap once"


def sketched(trees: Path, order: str = ORDERED, needs_next: str = "base") -> None:
    """The tree's ladder as an orientation over two sketches, each with its correspondence page,
    and the uncovered list on its own page."""
    (trees / "README.md").write_text(order)
    (trees / "sketches").mkdir(exist_ok=True)
    (trees / "correspondence").mkdir(exist_ok=True)
    (trees / "sketches" / "base.md").write_text(SKETCH["base"])
    (trees / "sketches" / "next.md").write_text(f"# Next\n\n**Needs.** [b]({needs_next}.md).\n")
    (trees / "correspondence" / "base.md").write_text("`formal/lean/A/B.lean`, `m.qnt`\n")
    (trees / "correspondence" / "next.md").write_text("`lean/A/D.lean`\n")
    (trees / "coverage.md").write_text(LADDER[LADDER.index(fm.UNCOVERED) :])


@pytest.mark.spine
def test_the_tables_credit_the_sketches_once_the_ladder_is_sketched(trees, monkeypatch):
    sketched(trees)
    assert run(monkeypatch) == 0
    assert run(monkeypatch, "--check") == 0
    lean = (trees / "lean" / "README.md").read_text()
    assert "| `A.C` | `A/C.lean` | the second | base |" in lean
    assert "| `A.D` | `A/D.lean` | a `p \\| q` heading | next |" in lean
    assert "| `m.qnt` | a model of m | base |" in (trees / "quint" / "README.md").read_text()


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("change", "gap"),
    [
        (lambda trees: sketched(trees, needs_next="next"), "needs next, which must precede it"),
        (
            lambda trees: (trees / "correspondence" / "next.md").unlink(),
            "sketches/next.md: no correspondence/next.md",
        ),
        (
            lambda trees: (trees / "coverage.md").write_text("no list\n"),
            "coverage.md's uncovered list needs one marker pair",
        ),
        (
            lambda trees: sketched(trees, ORDERED.replace(fm.ORDER + "\n", ""), "next"),
            "reading order needs one marker pair",
        ),
        (
            lambda trees: sketched(trees, ORDERED + LADDER[LADDER.index(fm.UNCOVERED) :]),
            "formal/README.md still holds an uncovered list",
        ),
        (
            lambda trees: sketched(trees, ORDERED + "\n## 1. A rung left behind\n"),
            "formal/README.md still holds rung 1",
        ),
    ],
    ids=[
        "needs-itself",
        "no-correspondence",
        "no-uncovered-list",
        "an-order-marker-lost",
        "two-uncovered-lists",
        "a-rung-left",
    ],
)
def test_a_sketched_ladder_out_of_order_or_incomplete_fails_the_check(
    trees, monkeypatch, capsys, change, gap
):
    sketched(trees)
    assert run(monkeypatch) == 0
    change(trees)
    assert run(monkeypatch, "--check") == 1
    assert gap in capsys.readouterr().err
