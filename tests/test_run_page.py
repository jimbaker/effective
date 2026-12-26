"""One run's page (`effective.run_page`): what it shows of the run and to whom, and what its links
ask for. A test follows the page's links, as a person whose browser runs no script does."""

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs

import pytest
from _layout import column
from _office import office_store, work
from fastapi.testclient import TestClient

from effective import operating, operating_api
from effective.api import await_event, call_tool
from effective.cost import MeteredInterpreter, Usage
from effective.display import COOKIE
from effective.graph.layout.elkjs import ElkLayoutError
from effective.graph.selection import MOST_NAMED, Chosen, Gesture
from effective.graph.view import Edge, Node, RunGraph, from_keys, phased, project, restrict
from effective.handlers.durable import DurableHandler
from effective.keys import Index, compose_key
from effective.keys.frame import scope_prefix
from effective.keys.registry import MapUnbuilt
from effective.nouns import verbs
from effective.operating_api import ActsOnReading, Served, SignedIn, System, api, read_to
from effective.operating_pages import Shell
from effective.run_page import Asked, RunShown, asked_of, run_page

ANSWER = "forty-two"

ASKED = ["step;tool:ask", "step;tool:ask#2"]
POSTED = ["step;tool:post", "step;tool:post#2"]
WAITS = "event;go"
"""The steps of `_talk`, by key: the asks, the posts, and the wait for `go`, which is a step until
the event arrives."""

GRANTS = {
    "tracer": ["run graph"],
    "reader": ["run show"],
    "overseer": ["run history"],
}


def _talk():
    """Two asks, an event it waits for, and two posts."""
    for _ in range(2):
        yield from call_tool("ask", {}, str)
    yield from await_event("go", dict)
    for _ in range(2):
        yield from call_tool("post", {}, str)


def _phase(key: str) -> str:
    return "asking" if "ask" in key else "opening" if key == "governed" else "finishing"


def _returning(key: str) -> str:
    """From `a` to `b`, back to `a`, and from there to `c`."""
    if key.startswith("step;tool:ask#"):
        return "a"
    return {"governed": "a", "step;tool:ask": "b"}.get(key, "c")


def _phases(graph):
    return phased(graph, _phase)


def _asks_only(graph):
    return restrict(graph, lambda node: "ask" in node.key)


VIEWS = {"phases": _phases, "asks": _asks_only}


class Read(HTMLParser):
    """A page as it is read: its text, each link's address by the words a person knows it by, how
    many nodes of the graph are marked, its ids, the steps its panel holds, the phases that lead to
    the next, and whether it reads itself again."""

    def __init__(self, status: int, markup: str) -> None:
        super().__init__()
        self.status = status
        self.text = ""
        self.links: dict[str, str] = {}
        self.beside: dict[str, str] = {}
        self.current: set[str] = set()
        self.marks: list[str] = []
        self.ids: list[str] = []
        self.steps: list[str] = []
        self.leads: list[str] = []
        self.phased = False
        self._leading = False
        self.refreshes = False
        self.standing = ""
        self._within: list[tuple[str, dict[str, str]]] = []
        self.feed(markup)

    def handle_starttag(self, tag, attrs):
        named = {name: value or "" for name, value in attrs}
        if tag == "a":
            self._within.append((tag, named))
            if label := named.get("aria-label"):
                self._keep(label, named)
        self.marks += [named["class"]] if named.get("class", "").startswith("ev-g-mark") else []
        self.steps += [named["data-step"]] if "data-step" in named else []
        self.phased |= named.get("class") == "run-phases"
        self._leading |= "next" in named.get("class", "").split()
        self.ids += [named["id"]] if "id" in named else []
        self.refreshes |= "data-refresh" in named
        self.standing = named.get("data-standing", self.standing)

    def handle_endtag(self, tag):
        if tag == "a":
            self._within.pop()

    def handle_data(self, data):
        if self.cdata_elem == "style":
            return
        self.text += data
        if self._leading and data.strip():
            self.leads.append(data)
            self._leading = False
        if self._within and "aria-label" not in self._within[-1][1]:
            self._keep(data, self._within[-1][1])

    def _keep(self, label: str, named: dict[str, str]) -> None:
        self.links[label] = named["href"]
        self.beside[label] = named.get("data-beside", "")
        self.current |= {label} if "aria-current" in named else set()


@pytest.fixture
def talk(tmp_path: Path):
    """A run of `_talk` that waits for its event: a function that opens its page, or the address a
    link of it names, as the holder of some roles; one that sends the event; and its task id."""
    with office_store("sqlite", tmp_path) as (engine, url, queue):

        @engine.register_task("talk")
        def talks(_params, ctx):
            tools = MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: ANSWER)
            return DurableHandler(ctx, tools).run(_talk)

        task = str(engine.spawn("talk", {}))
        work(engine)

        def opened(
            address: str | None = None,
            roles: str = "tracer reader overseer",
            views=VIEWS,
            layout=column,
            cookies=None,
        ) -> Read:
            app = api(
                url,
                queue=queue,
                layout=layout,
                authenticate=lambda _request: SignedIn("ann", frozenset(roles.split())),
                grants=GRANTS,
                system=System(views=views),
            )
            asked = address or Asked(task).to()
            got = TestClient(app, cookies=cookies).get("/view/run/graph" + asked)
            return Read(got.status_code, got.text)

        def move_on() -> None:
            engine.emit_event("go", {})
            work(engine)

        yield opened, move_on, task


@pytest.mark.spine
def test_a_phase_chosen_shows_its_steps_in_each_view_and_what_they_recorded(talk):
    opened, _move_on, _task = talk
    page = opened()
    assert (page.status, page.phased, page.marks, ANSWER in page.text) == (200, True, [], False)

    chose = opened(page.links["asking, 2 steps"])
    assert chose.steps == ASKED
    assert chose.text.count(ANSWER) == len(chose.steps)
    assert chose.marks == ["ev-g-mark"]  # both asks are one node with the loops folded
    assert "asking, 2 steps, chosen" in chose.links
    assert chose.current == {"Admin", "Graph", "Loops folded"}

    every = opened(chose.links["Every step"])
    assert every.marks == ["ev-g-mark"] * 2

    fewer = opened(every.links["Remove tool:ask"])
    assert fewer.steps == ASKED[1:]
    assert "asking, 1 of 2 steps, chosen in part" in fewer.links
    folded = opened(fewer.links["Loops folded"])
    assert folded.marks == ["ev-g-mark ev-g-mark--some"]

    assert opened(folded.links["Clear"]).marks == []


@pytest.mark.parametrize(
    ("phase", "leads", "also"),
    [
        (_phase, ["opening", "asking"], []),
        (_returning, ["a"], ["also to c", "also to a"]),
    ],
    ids=["one phase after another", "a phase gone back to"],
)
def test_a_phase_leads_to_the_next_where_the_run_went_there_and_says_where_else_it_went(
    talk, phase, leads, also
):
    opened, move_on, _task = talk
    move_on()
    page = opened(views={"phases": lambda graph: phased(graph, phase)})
    assert page.leads == leads
    assert re.findall(r"also to [abc]", page.text) == also
    assert all(any(said in label for label in page.links) for said in also)


def test_a_view_that_leaves_every_step_out_has_no_phases(talk):
    opened, _move_on, _task = talk
    page = opened(views={"none": lambda graph: restrict(graph, lambda _node: False)})
    assert (page.status, page.phased) == (200, False)
    assert "Choose a step to see" in page.text


def test_choosing_what_is_chosen_lets_it_go_and_beside_it_adds_or_takes_out(talk):
    opened, _move_on, _task = talk
    asking = opened(opened().links["asking, 2 steps"])
    assert opened(asking.links["asking, 2 steps, chosen"]).marks == []

    both = opened(asking.beside["finishing, 1 step, waiting"])
    assert both.steps == [*ASKED, WAITS]
    assert opened(both.beside["finishing, 1 step, waiting, chosen"]).steps == ASKED


def test_a_link_to_a_phase_takes_in_the_steps_the_run_adds_to_it(talk):
    opened, move_on, _task = talk
    link = opened().links["finishing, 1 step, waiting"]
    assert opened(link).steps == [WAITS]
    move_on()
    assert opened(link).steps == POSTED


def test_the_page_of_a_waiting_run_links_the_step_that_waits_and_is_read_again_until_it_ends(talk):
    opened, move_on, _task = talk
    waiting = opened()
    assert waiting.refreshes
    assert opened(waiting.links["go"]).steps == [WAITS]
    move_on()
    assert not opened().refreshes


def test_a_page_heads_a_run_by_the_one_reading_its_body_shows(talk, monkeypatch):
    opened, _move_on, _task = talk
    kept, asked = operating_api.read_to, []

    def missed(served, verb, *rest):
        status, said = kept(served, verb, *rest)
        asked.append(verb.name)
        return (
            (409, {"records": [], "refused": "no run"})
            if verb.name == "run show"
            else (status, said)
        )

    monkeypatch.setattr(operating_api, "read_to", missed)
    assert not opened().refreshes
    assert asked.count("run show") == 1
    asked.clear()
    assert opened(Asked("01a275c9-82b8-73f9-ab01-40189a3787de").to()).status == 409
    assert asked.count("run show") == 1


def test_a_run_that_ends_while_its_page_is_read_is_read_once_more(talk, monkeypatch):
    opened, move_on, _task = talk
    kept, reads = operating_api.read_to, []

    def ending(*args):
        said = kept(*args)
        if not reads:
            move_on()
        reads.append(args)
        return said

    monkeypatch.setattr(operating_api, "read_to", ending)
    assert opened().refreshes
    assert not opened().refreshes


@pytest.mark.parametrize(
    ("roles", "shown"),
    [
        ("tracer", (False, False)),
        ("tracer reader", (True, False)),
        ("tracer overseer", (False, True)),
        ("tracer reader overseer", (True, True)),
    ],
)
def test_a_page_holds_only_what_the_verbs_would_tell_its_reader(talk, roles, shown):
    opened, _move_on, _task = talk
    page = opened(Asked(_task).to(picks=(Gesture("add", "phases", "asking"),)), roles=roles)
    assert page.steps == ASKED
    assert ("talk" in page.text, ANSWER in page.text) == shown


def test_a_person_granted_no_graph_is_shown_nothing_of_the_run(talk):
    opened, _move_on, _task = talk
    page = opened(roles="reader overseer")
    assert (page.status, "asking" in page.text) == (403, False)


def test_steps_a_view_leaves_out_are_counted_and_only_the_chosen_can_be_drawn(talk):
    opened, _move_on, _task = talk
    every = (Gesture("add", "phases", "asking"), Gesture("add", "phases", "finishing"))
    page = opened(Asked(_task, "asks", every).to())
    assert "leaves out 1 of them" in page.text

    one = Asked(_task, "unrolled", (Gesture("add", "phases", "finishing"),))
    drawn = []

    def noting(graph):
        drawn.append([node.kind for node in graph.nodes])
        return column(graph)

    opened(opened(one.to()).links["Show only these"], layout=noting)
    assert drawn == [["await"]]


def test_a_choice_the_run_does_not_hold_or_no_page_wrote_is_said_and_the_rest_stand(talk):
    opened, _move_on, task = talk
    picks = (Gesture("add", "phases", "shipping"), Gesture("add", "phases", "asking"))
    page = opened(Asked(task, picks=picks).to() + "&pick=nonsense")
    assert "called shipping" in page.text
    assert "could not be read" in page.text
    assert page.steps == ASKED


def test_choices_that_choose_nothing_can_be_cleared_and_clicks_do_not_lengthen_the_address(talk):
    opened, _move_on, task = talk
    lost = opened(Asked(task, picks=(Gesture("add", "phases", "shipping"),)).to())
    assert "pick" not in lost.links["Clear"]

    page = opened()
    for _ in range(3):
        page = opened(page.links["Add await go"])
        page = opened(page.links["Remove await go"])
    assert "pick" not in page.links["Every step"]


@pytest.mark.parametrize("name", ["phases", "view"])
def test_each_link_of_a_page_has_an_id_of_its_own(talk, name):
    """A phase and its node in the graph are one node of one view, and a view goes by any name."""
    opened, _move_on, task = talk
    named = {name: lambda graph: phased(graph, lambda _key: "cycles")}
    page = opened(Asked(task, name).to(), views=named)
    assert name.capitalize() in page.current
    assert len(set(page.ids)) == len(page.ids)


def _outside(_graph):
    raise operating.OutsideView("not a talk")


def _unbuilt(_graph):
    raise MapUnbuilt("no key map is built")


@pytest.mark.parametrize(
    ("views", "view", "status", "said"),
    [
        ({"a": _outside, "b": _phases}, None, 200, "asking"),
        ({"a": _outside}, "a", 409, "not a talk"),
        ({"a": _unbuilt}, None, 409, "no key map is built"),
        ({}, "elsewhere", 409, "there is no view elsewhere"),
    ],
    ids=["a view refuses", "the view asked for refuses", "a view breaks", "no such view"],
)
def test_a_view_that_does_not_draw_the_run_is_said_when_it_was_asked_for_or_broke(
    talk, views, view, status, said
):
    opened, _move_on, task = talk
    page = opened(Asked(task, view).to(), views=views)
    assert (page.status, said in page.text, "tool:ask" in page.text) == (status, True, True)


def test_a_host_with_no_key_map_opens_a_run_step_by_step_and_says_why_when_asked_to_fold(
    talk, monkeypatch
):
    opened, _move_on, task = talk
    monkeypatch.setattr(operating, "VIEWS", {**operating.VIEWS, "cycles": _unbuilt})
    page = opened()
    assert (page.status, "Every step" in page.current) == (200, True)
    assert "Loops folded" not in page.links
    asked = opened(Asked(task, "cycles").to())
    assert (asked.status, "no key map is built" in asked.text) == (409, True)


def test_the_run_is_read_once_for_every_view(talk, monkeypatch):
    opened, _move_on, _task = talk
    reads = []
    kept = operating.run_graph

    def counting(*args, **kwargs):
        reads.append(args)
        return kept(*args, **kwargs)

    monkeypatch.setattr(operating, "run_graph", counting)
    opened(opened().links["asking, 2 steps"])
    assert len(reads) == 2  # one for each page


def test_a_run_the_store_does_not_hold_is_refused_as_the_verb_refuses_it(talk):
    opened, _move_on, _task = talk
    page = opened(Asked("00000000-0000-0000-0000-000000000000").to())
    assert (page.status, "holds no run" in page.text) == (409, True)


def _broken(_graph):
    raise ElkLayoutError("the worker exited")


@pytest.mark.parametrize("layout", [None, _broken])
def test_a_graph_that_is_not_drawn_leaves_every_step_to_choose_from(talk, layout):
    opened, _move_on, _task = talk
    page = opened(layout=layout)
    assert (page.status, "the worker exited" in page.text) == (200, layout is not None)
    assert opened(page.links["asking, 2 steps"], layout=layout).steps == ASKED
    assert opened(page.links["Add tool:ask"], layout=layout).steps == ASKED[:1]


@pytest.mark.parametrize("layout", [None, _broken])
def test_a_view_that_is_not_drawn_is_listed_with_the_steps_it_leaves_out_left_out(talk, layout):
    opened, _move_on, task = talk
    asking = (Gesture("add", "unrolled", "governed"),)

    def waits(asked: Asked) -> bool:
        page = opened(asked.to(), views={}, layout=layout)
        return "await go, waiting" in page.links

    assert waits(Asked(task, "unrolled"))
    assert waits(Asked(task, "unrolled", asking))
    assert not waits(Asked(task, "unrolled", asking, only=True))
    asks = opened(Asked(task, "asks").to(), views={"asks": _asks_only}, layout=layout)
    assert "await go, waiting" not in asks.links


def test_a_graph_is_told_in_words_and_each_node_says_what_joins_it(talk):
    """`_talk` asks twice before it waits, so with its loops folded the asks lead to the wait."""
    opened, _move_on, _task = talk
    page = opened()
    assert "3 nodes, in the order the run reached them. Waiting: await go." in page.text

    told = opened(Asked(_task, "steps").to(), views={"steps": lambda g: phased(g, _returning)})
    assert "The run branches after a." in told.text
    assert any(label.startswith("a, 2 steps, after b, then b or c") for label in told.links)


def test_a_node_s_name_tells_its_loop_and_few_of_many_lines_and_the_table_tells_all(talk):
    opened, _move_on, task = talk
    hub = Node("hub", "step")
    spokes = tuple(Node(f"spoke {at}", "step") for at in range(1, 7))
    lines = (Edge("hub", "hub", 4), *(Edge("hub", one.key) for one in spokes))
    star = RunGraph("run", (hub, *spokes), lines)
    told = ", ".join(["itself (4 times)", *(one.key for one in spokes)])
    for layout in (column, None):
        page = opened(Asked(task, "star").to(), views={"star": lambda _graph: star}, layout=layout)
        assert "hub, then itself (4 times), spoke 1, or 5 others" in page.links
        assert told in page.text
        assert "7 nodes, in the order the run reached them." in page.text


def test_phases_that_ran_side_by_side_have_no_arrow_from_one_to_the_next(talk):
    opened, _move_on, task = talk
    first, second = (
        Node(name, "step", path=((0, at),)) for at, name in enumerate(("left", "right"))
    )
    apart = RunGraph("run", (first, second), (Edge("left", "right"),))
    page = opened(Asked(task).to(), views={"phases": lambda _graph: apart})
    assert page.phased
    assert page.leads == []


def test_a_person_who_wants_the_table_first_has_the_drawing_under_it(talk):
    opened, _move_on, _task = talk
    page = opened(cookies={COOKIE + "first": "table"})
    assert page.text.index("leads to") < page.text.index("The drawing")
    assert len(set(page.ids)) == len(page.ids)
    assert "await go, waiting" in page.links


def test_a_person_is_told_when_the_run_waits_and_when_it_ends(talk):
    opened, move_on, _task = talk
    assert opened().standing == "The run is waiting on go"
    move_on()
    assert opened().standing == "The run has completed"


def test_a_node_listed_says_how_many_of_its_steps_are_chosen(talk):
    opened, _move_on, _task = talk
    page = opened(opened(layout=None).links["Add tool:ask"], views={}, layout=None)
    assert "1 of 2" in page.text


def test_a_node_that_no_link_can_name_is_drawn_without_one():
    whole = from_keys(
        "r1",
        [
            scope_prefix(compose_key(t"d:{Index(n)}")) + "step;tool:ask"
            for n in range(MOST_NAMED + 1)
        ],
    )
    merged = RunShown(
        Asked("t", "projected"),
        None,
        whole,
        {"projected": project(whole)},
        {},
        (),
        Chosen(frozenset()),
    )
    page = Read(200, run_page(merged, column, Shell()))
    assert not [label for label in page.links if label.startswith("tool:ask,")]


@pytest.mark.parametrize(
    "asked",
    [
        Asked("t"),
        Asked("t", "cycles"),
        Asked("t", None, (Gesture("add", "a view", "k + &=?#"),), only=True),
        Asked("t", "x", (Gesture("add", "a", "k"), Gesture("remove", "b", "k"))),
    ],
)
def test_an_address_asks_for_what_the_link_that_wrote_it_meant(asked):
    assert asked_of(parse_qs(asked.to().removeprefix("?"))) == asked


@pytest.mark.parametrize(
    "given",
    [
        {},
        {"task": ["a", "b"]},
        {"task": ["a"], "view": ["x", "y"]},
        {"task": ["-"]},
        {"task": ["a"], "queue": ["q"]},
    ],
)
def test_options_that_name_no_one_run_are_left_to_the_verb(given):
    assert asked_of(given) is None


def test_a_page_s_reading_refuses_a_verb_that_acts():
    (cancel,) = [verb for verb in verbs() if verb.name == "run cancel"]
    served = Served({}, lambda _request: SignedIn("ann", frozenset()), None, None)
    with pytest.raises(ActsOnReading, match="run cancel"):
        read_to(served, cancel, SignedIn("ann", frozenset()), {"task": ["t"]})
