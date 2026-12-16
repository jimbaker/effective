"""`effective.page_parts`: what each part of a system's page says, with the text it is given
escaped."""

from uuid import uuid4

from _html import elements
from tdom import html

from effective.operating import PhaseCounts, PhaseRecord
from effective.page_parts import (
    Bar,
    Passed,
    Tile,
    bars,
    phase_map,
    phase_path,
    tiles,
)


def _texts(part, tag: str) -> list[str]:
    return [" ".join(element.text.split()) for element in elements(str(html(part)), tag)]


def _attrs(part, name: str) -> list[str]:
    return [found.attrs[name] for found in elements(str(html(part))) if name in found.attrs]


def test_a_tile_says_its_figure_and_what_it_counts_and_links_to_it():
    part = tiles([Tile("3", "failed <b>", href="/receipts?state=failed", urgent=True)])
    assert (_texts(part, "b"), _texts(part, "a")) == (["3"], ["3 failed <b>"])
    assert _attrs(part, "href") == ["/receipts?state=failed"]


def test_bars_share_the_longest_and_one_of_nothing_or_less_draws_nothing_but_says_so():
    part = bars(
        "Person",
        [
            Bar("Lan", 10_000, "$10,000"),
            Bar("Jim", 2_500, "$2,500"),
            Bar("small", 1, "$1"),
            Bar("none", 0, "$0"),
            Bar("owed", -5, "-$5"),
        ],
    )
    said = ["Lan", "$10,000", "Jim", "$2,500", "small", "$1", "none", "$0", "owed", "-$5"]
    assert _texts(part, "span") == said
    assert _attrs(part, "style") == ["width: 100.0%", "width: 25.0%", "width: 0.0%"]


def test_the_phases_are_drawn_in_the_order_given_with_who_waits_and_fails_where_some_do():
    """The counts come in whatever order the runs met the phases: the system's order is drawn, a
    phase no run reached among them, and a phase the order leaves out comes last."""
    one, two = uuid4(), uuid4()
    counted = PhaseCounts(
        phases={
            "stray": PhaseRecord(reached=(one,)),
            "approve": PhaseRecord(reached=(one,), waiting=(one,)),
            "read": PhaseRecord(reached=(one, two), failed=(two,)),
        },
        outside={},
    )
    part = phase_map(["read", "approve", "record"], counted, lambda name: f"/runs?at={name}")
    assert _texts(part, "h3") == ["read", "approve", "record", "stray"]
    assert _texts(part, "b") == ["2", "1", "0", "1"]
    assert _texts(part, "span") == ["1 failed after it", "1 waiting"]
    assert _attrs(part, "href")[0] == "/runs?at=read"


def test_a_run_s_path_says_what_happened_in_each_phase_and_its_state_there():
    shown = [Passed("Read", t"<p>Avis, $120</p>"), Passed("Approve", "asked Lan", "waiting")]
    part = phase_path(shown)
    assert _texts(part, "h3") == ["Read", "Approve waiting"]
    assert _texts(part, "div") == ["Avis, $120", "asked Lan"]
