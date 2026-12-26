"""A selection of a run's steps (`effective.graph.selection`): what each view shows of it, and what
a link that holds it means once the run has moved on.

The laws are checked over every tape of up to `LONGEST` ops drawn from `OPS`, each a run a program
could record: two passes of a loop, two branches, a ledger row, and the row read."""

from itertools import product

import pytest

from effective.graph.selection import (
    MOST_NAMED,
    Gesture,
    Mark,
    beside,
    chosen,
    gestured,
    marked,
    outside,
    parsed,
)
from effective.graph.view import fold_cycles, from_keys, phased, project
from effective.keys import Index, compose_key
from effective.keys.frame import scope_prefix

OPS = (
    "d:0;step;tool:ask",
    "d:1;step;tool:ask",
    "gather:0,0;step;tool:read",
    "gather:0,1;step;tool:read",
    "ledger;due:m1",
    "ledger-read;due:m1",
)
LONGEST = 3
TAPES = [
    tape
    for length in range(1, LONGEST + 1)
    for tape in product(OPS, repeat=length)
    if len(set(tape)) == length
]


def _phase(key: str) -> str:
    return "asking" if "ask" in key else "reading" if "read" in key else "booking"


VIEWS = {
    "unrolled": lambda graph: graph,
    "cycles": fold_cycles,
    "projected": project,
    "phases": lambda graph: phased(graph, _phase),
}


def _drawn(tape):
    whole = from_keys("r1", tape)
    return {name: view(whole) for name, view in VIEWS.items()}


@pytest.mark.property
def test_a_node_chosen_in_one_view_is_whole_there_and_marks_every_view_by_its_steps():
    for tape in TAPES:
        views = _drawn(tape)
        for name, graph in views.items():
            for node in graph.nodes:
                steps = chosen(gestured("add", name, node) or (), views).steps
                assert steps == set(node.steps)
                assert marked(node, steps).whole
                for other in views.values():
                    shown = sum(marked(each, steps).chosen for each in other.nodes)
                    assert shown + len(outside(other, steps)) == len(steps)


@pytest.mark.property
def test_a_link_to_a_node_takes_in_the_steps_that_join_it_unless_its_view_can_split_it():
    for tape in TAPES:
        now = _drawn(tape)
        for cut in range(1, len(tape)):
            for name, graph in _drawn(tape[:cut]).items():
                for node in graph.nodes:
                    held = chosen(gestured("add", name, node) or (), now)
                    grown = {one.key: one.steps for one in now[name].nodes}
                    stands = node.steps if name == "projected" else grown[node.key]
                    assert (held.steps, held.lost) == (set(stands), ())


def test_a_discovered_group_a_later_step_splits_keeps_the_steps_a_link_took():
    """`project` reads its groups off the tape: these two steps are one node until the run records
    a third, and two from then on, neither named as the one was."""
    tape = (OPS[0], "d:1;step;tool:read")
    (group,) = _drawn(tape)["projected"].nodes
    link = gestured("add", "projected", group) or ()
    grown = _drawn((*tape, OPS[1]))
    assert group.key not in {node.key for node in grown["projected"].nodes}
    assert (chosen(link, grown).steps, chosen(link, grown).lost) == (set(tape), ())


@pytest.mark.parametrize(
    ("gestures", "steps"),
    [
        ([], set()),
        ([("add", "cycles", "d:*;step;tool:ask")], {OPS[0], OPS[1]}),
        (
            [("add", "cycles", "d:*;step;tool:ask"), ("remove", "unrolled", OPS[0])],
            {OPS[1]},
        ),
        (
            [
                ("add", "cycles", "d:*;step;tool:ask"),
                ("remove", "unrolled", OPS[0]),
                ("add", "phases", "asking"),
            ],
            {OPS[0], OPS[1]},
        ),
        ([("remove", "unrolled", OPS[0]), ("add", "unrolled", OPS[4])], {OPS[4]}),
    ],
    ids=["nothing", "a group", "a group less a step", "the later gesture stands", "removed first"],
)
def test_gestures_are_taken_in_order(gestures, steps):
    assert chosen([Gesture(*each) for each in gestures], _drawn(OPS)).steps == steps


@pytest.mark.property
def test_gestures_beside_others_choose_what_all_of_them_do_and_name_each_node_once():
    loop, asking = ("cycles", "d:*;step;tool:ask"), ("phases", "asking")
    nodes = (("unrolled", OPS[0]), ("unrolled", OPS[1]), loop, asking)
    clicks = [Gesture(does, *node) for does in ("add", "remove") for node in nodes]
    views = _drawn(OPS)
    for made in product(clicks, repeat=4):
        kept = beside(made[:3], made[3:])
        assert chosen(kept, views).steps == chosen(made, views).steps
        assert len({(one.view, one.key) for one in kept}) == len(kept)
        assert not kept or kept[0].does == "add"


def test_gestures_that_are_read_once_are_kept():
    asking = Gesture("add", "phases", "asking")
    assert beside(iter([asking]), iter(())) == (asking,)


def test_a_gesture_that_names_nothing_the_run_holds_is_reported_and_the_rest_stand():
    lost = Gesture("add", "phases", "shipping")
    held = chosen([lost, Gesture("add", "unrolled", OPS[4])], _drawn(OPS))
    assert (held.steps, held.lost) == ({OPS[4]}, (lost,))


@pytest.mark.parametrize(
    "gesture",
    [
        Gesture("add", "cycles", "d:*;step;tool:ask"),
        Gesture("remove", "cycles", "a key + more&less"),
        Gesture("add", "by day", "Monday"),
        Gesture("add", "by", "day Monday"),
        Gesture("add", "50%", "two  spaces, and one after "),
    ],
    ids=lambda gesture: gesture.key,
)
def test_a_gesture_reads_back_from_its_text(gesture):
    assert parsed(gesture.text) == gesture


@pytest.mark.parametrize(
    "text",
    ["", "cycles", "[]", '["add","cycles"]', '["drop","cycles","d:0"]', '["add","cycles",0]'],
)
def test_text_that_is_no_gesture_reads_as_none(text):
    assert parsed(text) is None


def test_a_discovered_group_of_more_steps_than_a_link_holds_has_no_link():
    tape = [
        scope_prefix(compose_key(t"d:{Index(n)}")) + "step;tool:ask" for n in range(MOST_NAMED + 1)
    ]
    (group,) = _drawn(tape)["projected"].nodes
    assert gestured("add", "projected", group) is None
    (loop,) = _drawn(tape)["cycles"].nodes
    assert gestured("add", "cycles", loop) is not None


@pytest.mark.parametrize(("steps", "mark"), [(0, Mark(0, 2)), (1, Mark(1, 2)), (2, Mark(2, 2))])
def test_a_mark_counts_the_node_s_chosen_steps(steps, mark):
    (loop, *_) = _drawn(OPS)["cycles"].nodes
    held = marked(loop, set(OPS[:steps]))
    assert (held, held.whole, held.partial) == (mark, steps == 2, steps == 1)
