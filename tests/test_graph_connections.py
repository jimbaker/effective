"""What a graph connects (`effective.graph.connections`), for one who does not see its lines."""

from effective.graph.connections import Line, connected
from effective.graph.view import PARKED, Edge, Node, RunGraph


def _graph(*nodes: Node | str, lines: str = "", edges: tuple[Edge, ...] = ()) -> RunGraph:
    held = tuple(one if isinstance(one, Node) else Node(one, "step") for one in nodes)
    return RunGraph("run", held, (*(Edge(src, dst) for src, dst in lines.split()), *edges))


def _keys(lines) -> dict[str, tuple[str, ...]]:
    return {key: tuple(line.key for line in each) for key, each in lines.items()}


def test_only_what_the_order_does_not_already_tell_is_told_of_a_node():
    """`a` splits to `b` and `c`, which join at `d`; `e` follows, and goes back to `a`."""
    held = connected(_graph(*"abcde", lines="ab ac bd cd de ea"))
    assert (held.branches, held.joins) == (("a",), ("d",))
    assert _keys(held.departs) == {"a": ("b", "c"), "b": ("d",), "e": ("a",)}
    assert _keys(held.arrives) == {"a": ("e",), "c": ("a",), "d": ("b", "c")}


def test_a_node_that_leads_nowhere_is_told_from_one_that_leads_to_the_next():
    joined, apart = connected(_graph("a", "b", lines="ab")), connected(_graph("a", "b"))
    assert (joined.departs, apart.departs) == ({}, {"a": ()})


def test_a_loop_and_a_line_gone_along_several_times_are_told():
    held = connected(_graph("a", "b", edges=(Edge("a", "a", 4), Edge("a", "b", 2))))
    assert held.departs == {"a": (Line("a", 4), Line("b", 2))}
    assert held.arrives == {"a": (Line("a", 4),), "b": (Line("a", 2),)}
    assert held.branches == ()


def test_branches_that_ran_side_by_side_do_not_lead_to_each_other():
    """`b` and `c` ran in two branches of one gather; `b` was recorded first."""
    b, c = Node("b", "step", path=((0, 0),)), Node("c", "step", path=((0, 1),))
    held = connected(_graph("a", b, c, lines="ab ac bc"))
    assert held.after["b"] == (Line("c", beside=True),)
    assert held.departs == {"a": (Line("b"), Line("c")), "b": ()}
    assert held.joins == ()
    assert _keys(held.besides) == {"b": ("c",), "c": ("b",)}


def test_where_the_run_stands_is_told_by_state():
    held = connected(
        _graph("a", Node("b", "step", state="failed"), Node("c", "await", state=PARKED))
    )
    assert held.standing == {"failed": ("b",), PARKED: ("c",)}
