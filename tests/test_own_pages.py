"""A system's own pages (`operating_api.Page`): served behind the operating pages' sign-in and
grants, linked where a person may open them, and refused at the start when they could not work."""

import pytest
from _office import office_store, register_office, spawn_office
from fastapi import FastAPI
from fastapi.testclient import TestClient

from effective import operating
from effective.operating_api import (
    NotAPagePath,
    NotFound,
    NotSignedIn,
    Page,
    PageNeeds,
    RouteTaken,
    SignedIn,
    System,
    Visit,
    _is_at,
    api,
)

GRANTS = {"reader": ["run list", "run show"], "clerk": ["queue show"]}


def _signed_in(request) -> SignedIn:
    if (role := request.headers.get("x-role")) is None:
        raise NotSignedIn()
    return SignedIn("pat", frozenset({role}))


def _home(visit: Visit):
    runs = operating.runs(visit.store, queue=visit.queue, workflow=visit.asked.get("workflow"))
    rows = [t"<li><a href={visit.to(f'runs/{r.task_id}')}>{r.workflow}</a></li>" for r in runs]
    return t"<p>{visit.who.name} sees</p><ul>{rows}</ul>"


def _one(visit: Visit):
    held = {str(run.task_id): run for run in operating.runs(visit.store, queue=visit.queue)}
    if (run := held.get(visit.named["task_id"])) is None:
        raise NotFound(visit.named["task_id"] + " is no run here")
    return t"<p>{run.workflow} is {run.state}</p>"


HOME = Page("/", "The office", _home, needs=("run list",), style=".office {}")
ONE = Page("/runs/{task_id}", "One run", _one, needs=("run show",))


def _client(url: str = "unused.db", queue: str = "default", *pages: Page, root: str = ""):
    app = api(
        url,
        queue=queue,
        register=register_office,
        authenticate=_signed_in,
        grants=GRANTS,
        signin="signin",
        system=System(pages=tuple(pages)),
    )
    return TestClient(app, headers={"x-role": "reader"}, root_path=root)


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


@pytest.mark.parametrize("root", ["", "/office"])
def test_a_person_lands_on_the_system_s_home_and_opens_a_run_from_it(store, root):
    engine, url, queue = store
    spawn_office(engine)
    client = _client(url, queue, HOME, ONE, root=root)
    (note,) = operating.runs(url, queue=queue, workflow="note")

    home = client.get("/", params={"workflow": "note"}).text
    assert "pat sees" in home
    assert ".office {}" in home
    assert "write-off" not in home
    assert f'href="{root}/runs/{note.task_id}"' in home
    assert "note is completed" in client.get(f"/runs/{note.task_id}").text


def test_a_page_s_own_answers_to_a_request_it_cannot_show(store):
    """No one is asked of the store before they are signed in and granted what the page needs."""
    _engine, url, queue = store
    client = _client(url, queue, HOME, ONE)
    assert client.get("/runs/absent").status_code == 404
    assert "absent is no run here" in client.get("/runs/absent").text
    refused = client.get("/", headers={"x-role": "clerk"})
    assert refused.status_code == 403
    assert "run list" in refused.text
    assert "pat sees" not in refused.text
    del client.headers["x-role"]
    unsigned = client.get("/")
    assert unsigned.status_code == 401
    assert 'href="/signin"' in unsigned.text


def test_the_pages_a_person_may_open_are_linked_by_title_and_no_other():
    def linked(role: str) -> bool:
        client = _client("unused.db", "default", HOME, ONE)
        shown = client.get("/view/index", headers={"x-role": role}).text
        assert "One run" not in shown  # its path needs a run's id
        return '<a href="/">The office</a>' in shown

    assert linked("reader")
    assert not linked("clerk")


def test_a_path_with_no_parameter_is_reached_ahead_of_one_whose_parameter_it_fills():
    every = Page("/cases/{case}", "Case", lambda v: t"<p>case {v.named['case']}</p>", needs=())
    board = Page("/cases/board", "Board", lambda _v: t"<p>every case</p>", needs=())
    client = _client("unused.db", "default", every, board)
    assert "every case" in client.get("/cases/board").text
    assert "case 7" in client.get("/cases/7").text
    with pytest.raises(RouteTaken):
        _client("unused.db", "default", every, Page("/cases/{id}", "Again", _home, needs=()))


@pytest.mark.parametrize(
    ("root", "address", "held"),
    [
        ("", "/cases/INV:123", True),
        ("/office", "/office/cases/7", True),
        ("/office/", "/office/cases/7", True),
        ("/office", "/cases/7", False),
        ("", "/cases/a/b", False),
        ("", "//cases/a", False),
        ("", "https://elsewhere.example/cases/7", False),
        ("", "//elsewhere.example/cases/7", False),
        ("", "", False),
    ],
)
def test_an_act_returns_to_a_page_only_at_an_address_the_server_gives_it(root, address, held):
    every = Page("/cases/{case}", "Case", _home, needs=())
    assert _is_at(every, address, root) is held


def test_a_home_mounted_under_a_path_is_at_that_path_with_its_slash():
    """`/office` is the parent application's to answer; `/office/` is the mounted one's home."""
    parent = FastAPI()
    parent.add_api_route("/office", lambda: "the directory")
    home = Page("/", "The office", lambda v: t"<a href={v.to('/')}>home</a>", needs=())
    parent.mount("/office/", _client("unused.db", "default", home).app)
    shown = TestClient(parent, headers={"x-role": "reader"}).get("/office/")
    assert 'href="/office/"' in shown.text


def test_a_host_that_builds_on_the_api_keeps_its_own_root():
    client = _client()
    client.app.add_api_route("/", lambda: "the host's", methods=["GET"])
    assert client.get("/").json() == "the host's"


@pytest.mark.parametrize(
    "path", ["/signin", "/signout", "/run/board", "/view/mine", "/hooks/mail", "/docs"]
)
def test_a_page_under_a_path_the_server_answers_itself_is_refused(path):
    with pytest.raises(RouteTaken, match=path):
        _client("unused.db", "default", Page(path, "Mine", _home, needs=()))


def test_two_pages_at_one_path_and_a_page_no_one_could_be_granted_are_refused():
    with pytest.raises(RouteTaken, match="/"):
        _client("unused.db", "default", HOME, HOME)
    with pytest.raises(PageNeeds, match="run sing"):
        _client("unused.db", "default", Page("/song", "Song", _home, needs=("run sing",)))


@pytest.mark.parametrize("path", ["desk", "/Desk", "/desk/", "/{any}", "/desk/{any}/more", ""])
def test_a_page_path_is_lowercase_segments_and_at_most_a_last_parameter(path):
    with pytest.raises(NotAPagePath):
        Page(path, "Desk", _home, needs=())
