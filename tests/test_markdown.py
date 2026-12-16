"""`markdown` and `table`: a value is literal text, and a table reads aligned rendered or not."""

import pytest

from effective.markdown import Markdown, markdown, plain, table


@pytest.mark.parametrize(
    ("value", "rendered"),
    [
        ("plain", "plain"),
        ("a | b", "a \\| b"),
        ("*bold* _it_ `code`", "\\*bold\\* \\_it\\_ \\`code\\`"),
        ("<script>", "\\<script\\>"),
        ("[link](x)", "\\[link\\](x)"),
        ("x\n# heading", "x \\# heading"),
        ("back\\slash", "back\\\\slash"),
    ],
    ids=[
        "plain",
        "pipe",
        "emphasis and code",
        "markup",
        "link",
        "newline then heading",
        "backslash",
    ],
)
def test_a_hole_renders_as_literal_inline_text(value, rendered):
    assert markdown(t"{value}") == rendered


def test_static_text_keeps_its_markup_and_a_nested_template_composes():
    name = "a*b"
    inner = t"**{name}**"
    assert markdown(t"# Report\n{inner} done") == "# Report\n**a\\*b** done"


def test_a_hole_takes_its_format_spec_and_conversion():
    ratio, label = 0.5, "x"
    assert markdown(t"{ratio:.0%} {label!r}") == "50% 'x'"


def test_a_table_pads_every_column_to_its_widest_cell():
    rendered = table(["policy", "ops"], [["worth | corroborating", 60], ["breadth", 103]])
    assert rendered.splitlines() == [
        "| policy                 | ops |",
        "| ---------------------- | --- |",
        "| worth \\| corroborating | 60  |",
        "| breadth                | 103 |",
    ]


def test_a_wide_character_takes_two_columns():
    assert table(["name"], [["日本"], ["abcd"]]).splitlines() == [
        "| name |",
        "| ---- |",
        "| 日本 |",
        "| abcd |",
    ]


def test_a_cell_template_keeps_its_markup_and_escapes_a_static_pipe():
    n = 2
    assert table(["correct"], [[t"**{n}** of {n} | all"]]).splitlines()[2] == (
        "| **2** of 2 \\| all |"
    )


def test_a_row_of_the_wrong_width_is_refused():
    with pytest.raises(ValueError, match="rows \\[1\\] are not 2 cells wide"):
        table(["a", "b"], [["1", "2"], ["3"]])


def test_a_table_splices_into_a_template_as_rendered():
    rendered = table(["a_b"], [["*x*"]])
    assert markdown(t"## Totals\n\n{rendered}") == "## Totals\n\n" + rendered


PIPE = "a|b"


@pytest.mark.parametrize(
    "cell",
    [
        t"{PIPE}",
        t"{markdown(t'{PIPE}')}",
        t"{t'{PIPE}'}",
        t"a|b",
        t"{markdown(t'a|b')}",
        t"a\\|b",
    ],
    ids=[
        "a value",
        "a value rendered first",
        "a value in a nested template",
        "static text",
        "static text rendered first",
        "static text escaped by its author",
    ],
)
def test_a_pipe_in_a_cell_is_escaped_once_however_it_arrives(cell):
    assert table(["c"], [[cell]]).splitlines()[2] == "| a\\|b |"


def test_a_cell_that_spans_lines_is_refused():
    with pytest.raises(ValueError, match="row 0, column 0 spans lines"):
        table(["c"], [[t"{table(['x'], [['1']])}"]])


def test_a_string_is_markdown_only_when_a_processor_rendered_it():
    assert isinstance(markdown(t"x"), Markdown)
    assert isinstance(table(["a"], [["1"]]), Markdown)


@pytest.mark.parametrize(
    ("value", "rendered"),
    [
        ("src/my_report.py", "`src/my_report.py`"),
        ("a `tick`", "`` a `tick` ``"),
        ("`x", "`` `x ``"),
        ("two\nlines", "`two lines`"),
        ("", "` `"),
    ],
    ids=["a path", "a backtick inside", "a backtick at an end", "a newline", "nothing"],
)
def test_a_code_hole_renders_its_value_verbatim_in_a_code_span(value, rendered):
    assert markdown(t"{value:code}") == rendered


def test_a_code_hole_in_a_cell_escapes_only_its_pipe():
    path = "a_b|c"
    assert table(["c"], [[t"{path:code}"]]).splitlines()[2] == "| `a_b\\|c` |"


def test_plain_text_formats_each_hole_and_escapes_nothing():
    invoice, cents = "INV_BOB|*1*", 1200000
    assert plain(t"a credit of ${cents / 100:,.2f} on {invoice} {t'to {"acct:bob"!r}'}") == (
        "a credit of $12,000.00 on INV_BOB|*1* to 'acct:bob'"
    )


@pytest.mark.parametrize(
    "value", ["AT&T &copy; &#169;", "a | b", "*x* <y> [z](w)"], ids=["entities", "pipe", "markup"]
)
def test_a_hole_drawn_on_a_terminal_reads_as_given(value):
    """Rich draws markdown, so a hole's text reads as given only if nothing in it is markup: an
    entity included, which a renderer would otherwise resolve."""
    from io import StringIO

    from rich.console import Console
    from rich.markdown import Markdown as Drawn

    out = StringIO()
    Console(file=out, width=200, color_system=None).print(Drawn(markdown(t"{value}")))
    assert out.getvalue().strip() == value
