"""How a browser has the pages drawn (`effective.display`): each setting is kept in that browser
and in no other, whoever is logged in, and one that cannot be read is no choice."""

from pathlib import Path

import pytest
from _html import elements, one
from fastapi.testclient import TestClient

from effective.display import CHOICES, COOKIE, Display, display_of
from effective.operating_api import NotSignedIn, SignedIn, api

CHOSEN = {"first": "table", "updates": "asked", "density": "compact", "scheme": "dark"}


def nobody(_request):
    raise NotSignedIn()


@pytest.fixture
def store(tmp_path: Path) -> str:
    return str(tmp_path / "runs.db")


HERE = {"origin": "http://testserver"}


def browser(store: str, who=lambda _request: SignedIn("ann")) -> TestClient:
    return TestClient(api(store, authenticate=who, grants=None), headers=HERE)


def held(client: TestClient) -> dict[str, str]:
    """The choice each group of the settings page shows as made."""
    markup = client.get("/view/display").text
    return {
        box.attrs["name"]: box.attrs["value"]
        for box in elements(markup, "input")
        if box.attrs.get("type") == "radio" and "checked" in box.attrs
    }


@pytest.mark.parametrize("who", [lambda _request: SignedIn("ann"), nobody], ids=["ann", "no one"])
def test_what_a_browser_saves_is_what_it_is_shown_and_another_is_shown_its_own(store, who):
    mine, another = browser(store, who), browser(store, who)
    assert held(mine) == {"first": "drawing", "updates": "itself", "density": "", "scheme": ""}
    saved = mine.post("/view/display", data=CHOSEN)
    assert one(saved.text, "p", role="status").text
    assert held(mine) == CHOSEN
    assert held(another) != CHOSEN


def test_a_choice_taken_back_is_forgotten(store):
    client = browser(store)
    client.post("/view/display", data=CHOSEN)
    client.post("/view/display", data=CHOSEN | {"scheme": "", "density": ""})
    assert held(client) == CHOSEN | {"scheme": "", "density": ""}


def test_every_page_is_drawn_as_the_browser_chose(store):
    client = browser(store)
    chosen = ":root, body { color-scheme: dark !important; }"
    assert chosen not in client.get("/view/index").text
    client.post("/view/display", data=CHOSEN)
    assert chosen in client.get("/view/index").text


@pytest.mark.parametrize(
    ("sent", "status"),
    [
        ({"sec-fetch-site": "same-origin"}, 200),
        ({"sec-fetch-site": "cross-site"}, 403),
        ({"sec-fetch-site": "same-site"}, 403),
        ({"origin": "http://testserver"}, 200),
        ({"origin": "http://elsewhere.example"}, 403),
        ({"origin": "null"}, 403),
        ({}, 403),
    ],
    ids=lambda sent: str(sent) if isinstance(sent, dict) else "",
)
def test_only_a_page_of_this_server_saves_the_settings(store, sent, status):
    client = TestClient(api(store, authenticate=nobody, grants=None))
    answer = client.post("/view/display", data=CHOSEN, headers=sent)
    assert (answer.status_code, bool(client.cookies)) == (status, status == 200)


@pytest.mark.parametrize("name", CHOICES)
def test_a_cookie_that_holds_no_choice_of_its_setting_is_no_choice(name):
    assert display_of({COOKIE + name: "}</style>"}) == Display()
