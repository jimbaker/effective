"""`effective.together`: the firm and deep research on one server, behind one login, each with its
own store and its own say in who may do what."""

import re
from collections.abc import Callable
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from _html import elements, one
from _issuer import CLIENT, ISSUER, Issuer
from _places import reached
from fastapi import FastAPI
from fastapi.testclient import TestClient

from effective import operating
from effective.config.stores import EnvironStore
from effective.navigation import App
from effective.serving import Person
from effective.signin import OidcKind
from effective.theme import Theme
from effective.together import Member, NotTogether, Why, together
from examples.agentfirm.deployment import deployment_config, production
from examples.agentfirm.operate import requested
from examples.deep_research.deployment import LOCAL
from examples.together.__main__ import main, members

HERE = "http://127.0.0.1:8000"
AGENT_FIRM, RESEARCH = ("Agent firm", "/firm/"), ("Deep research", "/research/")


@pytest.fixture
def both(tmp_path, monkeypatch) -> list[Member]:
    """Both examples as their deployments set them up, over stores of the test's own, with a case
    in the firm that waits for a decision."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RESEARCH_CONFIG", str(LOCAL.with_name("kestrel.yaml")))
    monkeypatch.delenv("FIRM_CONFIG", raising=False)
    firm, research = members(str(tmp_path / "firm.db"))
    case = requested(firm.store, "sla-cap", deployment_config())
    operating.start_runs(firm.store, production, [case])
    operating.work(firm.store, production, until_empty=True)
    (tmp_path / ".kestrel").mkdir()
    operating.store_init(research.store)
    return [replace(one, layout=None) for one in (firm, research)]


@pytest.fixture
def as_person(both) -> Callable[[str], TestClient]:
    """A browser logged in, as the person it is given, on a server of `both`."""
    app = together(both, origin=HERE, theme=Theme("Office"))

    def browser(name: str) -> TestClient:
        client = TestClient(app, base_url=HERE)
        client.post("/login", data={"name": name}, headers={"origin": HERE}).raise_for_status()
        return client

    return browser


def links(shown: str, label: str, *, marked: bool = False) -> list[tuple[str, str]]:
    """The links of a page's navigation called `label`, or those of them that are `marked` as the
    place shown: what each says, and where it leads."""
    found = re.search(rf'<nav aria-label="{label}">.*?</nav>', shown, re.S)
    listed = elements(found[0], "a") if found else []
    return [
        (link.text.strip(), link.attrs["href"])
        for link in listed
        if not marked or link.attrs.get("aria-current")
    ]


@pytest.mark.journey
@pytest.mark.parametrize("name", ["controller", "cfo", "auditor", "admin", "ops", "researcher"])
def test_each_person_reaches_the_pages_their_roles_open_and_meets_no_refusal(as_person, name):
    found = reached(as_person(name), "/", most=900)
    assert found.refused == {}
    opened = {path.split("/")[1] for path in found.paths} & {"firm", "research"}
    expected = {"ops": {"firm"}, "researcher": {"research"}}.get(name, {"firm", "research"})
    assert opened == expected
    assert {act.split("/")[1] for act in found.acts} <= expected
    assert found.shared == {}


@pytest.mark.parametrize("name", ["controller", "auditor"])
def test_a_person_with_two_apps_moves_between_them_from_every_page(as_person, name):
    client = as_person(name)
    for path in ("/", "/firm/", "/firm/view/run/list", "/research/", "/research/view/index"):
        shown = client.get(path).raise_for_status().text
        assert links(shown, "Apps") == [AGENT_FIRM, RESEARCH], path
        assert one(shown, "form", action="/logout").attrs["method"] == "post"
        here = [app for app in (AGENT_FIRM, RESEARCH) if path.startswith(app[1])]
        assert links(shown, "Apps", marked=True) == here, path


@pytest.mark.parametrize(
    ("name", "home", "refused"),
    [("ops", "/firm/", "research"), ("researcher", "/research/", "firm")],
)
def test_a_person_with_one_app_goes_straight_to_it_and_is_kept_out_of_the_other(
    as_person, name, home, refused
):
    client = as_person(name)
    landed = client.get("/")
    assert landed.url.path == home
    assert links(landed.text, "Apps") == []
    for page in ("/", "/view/index", "/view/run/list", "/view/run/graph?task=any"):
        kept_out = client.get(f"/{refused}{page}", follow_redirects=False)
        assert kept_out.status_code == 403, page
        assert f"{name} has no role here" in kept_out.text
        assert links(kept_out.text, "Main") == []
    asked = client.get(f"/{refused}/run/list")
    assert (asked.status_code, asked.json()["refused"]) == (403, f"{name} has no role here")
    posted = client.post(f"/{refused}/run/cancel", json={}, headers={"origin": HERE})
    assert posted.status_code == 403


def test_the_first_page_gives_each_app_with_the_places_a_person_has_in_it(as_person):
    shown = as_person("controller").get("/").text
    assert one(shown, "title").text == "Apps, Office"
    assert elements(shown, "a")[0].text == "Office"
    cards = [card.text for card in elements(shown, "li")]
    assert ["Approvals" in card for card in cards] == [True, False]
    assert ["Ask" in card for card in cards] == [False, True]


def test_the_display_pages_of_two_apps_have_their_own_titles_before_a_login(both):
    anyone = TestClient(together(both, origin=HERE, theme=Theme("Office")), base_url=HERE)
    at = ("/view/display", "/firm/view/display", "/research/view/display")
    titles = [one(anyone.get(path).raise_for_status().text, "title").text for path in at]
    assert titles == ["Display, Office", "Display, Agent firm", "Display, Deep research"]


@pytest.mark.parametrize("asked", ["/firm/view/run/list?state=waiting", "/research/ask"])
def test_one_login_leads_back_to_the_page_asked_for_and_one_logout_ends_it(as_person, asked):
    client = as_person("controller")
    client.post("/logout", headers={"origin": HERE})
    sent = client.get(asked, follow_redirects=False)
    login = sent.headers["location"]
    assert (sent.status_code, urlsplit(login).path) == (303, "/login")
    assert parse_qs(urlsplit(login).query) == {"to": [asked]}
    back = client.post(login, data={"name": "controller"}, headers={"origin": HERE})
    assert str(back.url) == HERE + asked
    assert client.get("/research/view/index").status_code == 200


def test_the_login_shows_which_apps_each_person_may_open(as_person):
    shown = as_person("ops").get("/login").text
    told = {b.attrs["value"]: b.text for b in elements(shown, "button") if "value" in b.attrs}
    apps = {
        name: [app for app, _ in (AGENT_FIRM, RESEARCH) if app in told[name]]
        for name in ("ops", "researcher", "cfo")
    }
    assert apps == {
        "ops": ["Agent firm"],
        "researcher": ["Deep research"],
        "cfo": ["Agent firm", "Deep research"],
    }


def test_an_act_in_one_app_changes_nothing_in_the_other(as_person, both):
    firm, research = both
    (waiting,) = operating.approvals(firm.store)
    client = as_person("controller")
    sent = client.post(
        "/firm/approval/approve", content=waiting.model_dump_json(), headers={"origin": HERE}
    )
    client.app.state.members["firm"].state.worker.join(30)
    assert sent.status_code == 200, sent.text
    assert waiting not in list(operating.approvals(firm.store))
    assert list(operating.approvals(research.store)) == []
    assert client.get("/research/run/list").json()["records"] == []
    missing = client.get("/research/run/show", params={"task": waiting.task_id})
    assert missing.status_code == 409


def test_display_settings_hold_in_every_app(as_person):
    client = as_person("cfo")
    assert client.get("/firm/view/display").status_code == 200
    assert as_person("ops").get("/research/view/display").status_code == 200
    client.post("/view/display", data={"scheme": "dark"}, headers={"origin": HERE})
    for path in ("/", "/firm/", "/research/"):
        assert "color-scheme: dark !important" in client.get(path).text


def mounted(app: FastAPI) -> TestClient:
    outer = FastAPI()
    outer.mount("/office", app)
    return TestClient(outer, base_url=HERE)


def proxied(app: FastAPI) -> TestClient:
    """A browser whose proxy takes `/office` off each path, before a server started with
    `--root-path /office`, which puts it back."""
    return TestClient(app, base_url=HERE, root_path="/office")


@pytest.mark.parametrize("served", [mounted, proxied])
def test_a_server_under_a_path_keeps_every_link_under_it(both, served):
    client = served(together(both, origin=HERE))
    asked = client.get("/office/firm/view/run/list", follow_redirects=False).headers["location"]
    back = client.post(asked, data={"name": "auditor"}, headers={"origin": HERE})
    assert back.url.path == "/office/firm/view/run/list"
    found = reached(client, "/office/", most=900)
    assert found.refused == {}
    assert all(path.startswith("/office/") for path in found.paths)


def oidc(both: list[Member], **settings: str) -> list[Member]:
    """`both` signed in through the test's issuer, each person by their email address."""
    signing = OidcKind.model_validate(
        {
            "kind": "oidc",
            "issuer": ISSUER,
            "client_id": CLIENT,
            "origin": "https://office.example",
            "scope": "operate",
            "client_secret": None,
            "session": {"scope": "office", "name": "session", "purpose": "signin"},
            "people_by": "email",
            "roles_by": "people",
            "trusted_proxies": [],
            "app_tokens": False,
            **settings,
        }
    )
    kept = EnvironStore(kind="environ", variables={"session": "OFFICE_SESSION_KEY"})
    return [
        replace(
            member,
            operators=member.operators.model_copy(
                update={
                    "signin": signing,
                    "stores": {**member.operators.stores, "office": kept},
                    "people": [
                        Person(name=f"{one.name}@office.example", roles=one.roles)
                        for one in member.operators.people
                    ],
                }
            ),
        )
        for member in both
    ]


@pytest.mark.parametrize(("name", "research"), [("cfo", 200), ("ops", 403)])
def test_an_identity_provider_logs_a_person_in_to_every_app(both, monkeypatch, name, research):
    issuer = Issuer()
    transport, client_class = httpx2.MockTransport(issuer), httpx2.Client
    monkeypatch.setattr(httpx2, "Client", lambda **settings: client_class(transport=transport))
    monkeypatch.setenv("OFFICE_SESSION_KEY", "k" * 32)
    client = TestClient(together(oidc(both), origin=""), base_url="https://office.example")
    sent = client.get("/login", params={"to": "/firm/"}, follow_redirects=False)
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    code = issuer.code_for(email=f"{name}@office.example")
    back = client.get("/signin/callback", params={"state": state, "code": code})
    assert (back.status_code, back.url.path) == (200, "/firm/")
    assert client.get("/research/view/index").status_code == research
    token = {
        "authorization": f"Bearer {issuer.token(email=f'{name}@office.example', scp='operate')}"
    }
    program = TestClient(client.app, base_url="https://office.example", headers=token)
    assert program.get("/firm/run/list").status_code == 200
    assert program.get("/research/run/list").status_code == research


def with_people(member: Member, people: list[Person]) -> Member:
    operators = member.operators.model_copy(update={"people": people})
    return replace(member, operators=operators)


def renamed(member: Member, path: str) -> Member:
    return replace(member, app=App(path, "Any"))


@pytest.mark.parametrize(
    ("change", "why", "path"),
    [
        (lambda both: [], Why.NONE, ""),
        (lambda both: [both[0], renamed(both[1], "firm")], Why.PATH, "firm"),
        (lambda both: [renamed(both[0], "login")], Why.PATH, "login"),
        (lambda both: [renamed(both[0], "a/b")], Why.PATH, "a/b"),
        (lambda both: [both[0], oidc(both)[1]], Why.SIGNIN, "research"),
        (lambda both: oidc(both, roles_by="claim"), Why.CLAIMS, "firm"),
        (
            lambda both: [both[0], replace(both[1], store=f"sqlite:///{both[0].store}")],
            Why.STORE,
            "research",
        ),
        (lambda both: [with_people(one, []) for one in both], Why.NOBODY, ""),
        (
            lambda both: [oidc(both)[0], oidc(both, client_id="another")[1]],
            Why.SIGNIN,
            "research",
        ),
    ],
    ids=["none", "taken", "reserved", "nested", "kinds", "claims", "store", "nobody", "clients"],
)
def test_systems_that_cannot_share_a_login_or_a_path_are_refused(both, change, why, path):
    with pytest.raises(NotTogether) as refused:
        together(change(both), origin=HERE)
    assert (refused.value.why, refused.value.path) == (why, path)


def test_sign_ins_that_read_a_secret_from_other_stores_are_refused(both):
    firm, research = oidc(both)
    other = EnvironStore(kind="environ", variables={"session": "ANOTHER_KEY"})
    apart = research.operators.model_copy(update={"stores": {"office": other}})
    with pytest.raises(NotTogether) as refused:
        together([firm, replace(research, operators=apart)], origin="")
    assert refused.value.why is Why.SIGNIN


def test_the_example_serves_both_apps_on_this_machine(both, monkeypatch, capsys):
    ran: list[tuple[FastAPI, str]] = []
    monkeypatch.setattr(
        "effective.serving.uvicorn.run", lambda app, *, host, **_: ran.append((app, host))
    )
    assert main(["serve", "--firm", both[0].store]) == 0
    ((app, host),) = ran
    assert (sorted(app.state.members), host) == (["firm", "research"], "127.0.0.1")
    assert main(["serve", "--host", "0.0.0.0"]) != 0
    assert "asks no password" in capsys.readouterr().err
