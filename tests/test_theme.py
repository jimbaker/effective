"""`effective.theme`: the copied stylesheet and script are the ones pinned, and every page the
server answers carries the system's theme."""

import re
from dataclasses import replace
from hashlib import sha256

import pytest
from _html import elements
from fastapi.testclient import TestClient
from tdom import Markup

from effective.operating_api import NotFound, NotSignedIn, Page, SignedIn, System, api
from effective.operating_pages import Shell, page
from effective.theme import ASSETS, EFFECTIVE, Theme, stylesheets

THEME = Theme(
    "Office & Co",
    style=":root { --primary: teal; }",
    logo=Markup('<svg viewBox="0 0 1 1"><path d="M0 0"/></svg>'),
    footer="Kept <private>",
)


def _pins() -> dict[str, str]:
    said = ASSETS.joinpath("PIN.txt").read_text(encoding="utf-8")
    return {name: digest for digest, name in re.findall(r"^([0-9a-f]{64})  (\S+)$", said, re.M)}


def test_each_copied_file_is_the_one_its_pin_records():
    copied = {
        f"{part}/{one.name}" for part in ("oat", "htmx") for one in (ASSETS / part).iterdir()
    }
    assert _pins().keys() == copied
    for name, digest in _pins().items():
        assert sha256(ASSETS.joinpath(name).read_bytes()).hexdigest() == digest, name


def test_every_variable_a_page_s_style_reads_is_one_the_stylesheet_sets():
    """A misspelled variable draws nothing and fails nowhere else."""
    ours = ASSETS.joinpath("pages.css").read_text(encoding="utf-8")
    read = set(re.findall(r"var\((--[a-z0-9-]+)", ours))
    assert read <= set(re.findall(r"(--[a-z0-9-]+):", " ".join(stylesheets())))


def test_a_page_s_styles_are_every_copied_sheet_then_effective_s_the_theme_s_and_its_own():
    shown = page("T", t"<p>b</p>", Shell(theme=THEME), style=".own { color: red; }")
    first, *sheets, theme, own = [found.text for found in elements(shown, "style")]
    assert first.startswith("@layer theme, base, components, animations, pages;")
    copied = {
        one.read_text("utf-8") for one in (ASSETS / "oat").iterdir() if one.name.endswith(".css")
    }
    assert set(sheets[:-1]) == copied
    assert sheets[-1] == ASSETS.joinpath("pages.css").read_text("utf-8")
    assert (theme, own) == (THEME.style, ".own { color: red; }")


def test_a_compact_theme_sets_the_operating_pages_close_and_leaves_the_system_s_own_as_they_are():
    dense = replace(THEME, compact=True)
    sheet = ASSETS.joinpath("compact.css").read_text("utf-8")

    def sheets(theme: Theme, **shown) -> list[str]:
        said = page("T", t"<p>b</p>", Shell(theme=theme), **shown)
        return [found.text for found in elements(said, "style")]

    assert sheets(dense) == [*sheets(THEME)[:-1], sheet, THEME.style]
    assert sheets(dense, current="/desk") == sheets(THEME, current="/desk")


def test_every_size_of_a_compact_page_s_text_has_a_least_of_eleven_pixels():
    def sizes(name: str) -> dict[str, str]:
        sheet = ASSETS.joinpath(name).read_text("utf-8")
        return dict(re.findall(r"(--text-\d+)\s*:\s*([^;]+);", sheet))

    set_here = sizes("compact.css")
    assert set_here.keys() == sizes("oat/01-theme.css").keys()
    least = r"max\(11px, (\d*\.?\d+rem|var\(--[\w-]+\)|calc\([^()]+\))\)"
    assert not {name for name, size in set_here.items() if not re.fullmatch(least, size)}


def test_the_run_page_s_facts_are_styled_on_that_page_alone():
    """A system's own page may use the word for a class of its own."""
    ours = ASSETS.joinpath("pages.css").read_text("utf-8")
    assert re.findall(r"^\s*\.facts\b", ours, re.M) == []


def _app(**given) -> TestClient:
    def authenticate(request) -> SignedIn:
        if "x-user" not in request.headers:
            raise NotSignedIn()
        return SignedIn(request.headers["x-user"], frozenset({"reader"}))

    def missing(_visit):
        raise NotFound("no such receipt")

    pages = (
        Page("/", "Home", lambda _visit: t"<p>home</p>", ("run list",)),
        Page("/receipts", "Receipts", lambda _visit: t"<p>all</p>", ("run list",)),
        Page("/receipts/new", "A new receipt", lambda _visit: t"<p>new</p>", ("run list",)),
        Page("/receipts/{one}", "One receipt", lambda _visit: t"<p>one</p>", ("run list",)),
        Page("/lost", "Lost", missing, ("run list",)),
        Page("/closed", "Closed", lambda _visit: t"", ("policy set",)),
    )
    grants = {"reader": ("run list", "event send")}
    app = api(
        ":memory:", authenticate=authenticate, grants=grants, system=System(pages=pages, **given)
    )
    return TestClient(app, headers={"x-user": "ann"})


@pytest.mark.parametrize(
    ("path", "status", "headers"),
    [
        ("/", 200, {}),
        ("/lost", 404, {}),
        ("/closed", 403, {}),
        ("/view/index", 200, {}),
        ("/view/event/send", 200, {}),
        ("/view/policy/set", 403, {}),
    ],
)
def test_every_page_carries_the_system_s_theme_a_refusal_s_among_them(path, status, headers):
    answered = _app(theme=THEME).get(path, headers=headers)
    assert answered.status_code == status
    (header,), (footer,) = elements(answered.text, "header"), elements(answered.text, "footer")
    assert "Office & Co" in header.text
    assert footer.text == "Kept <private>"
    assert elements(answered.text, "svg")
    assert THEME.style in answered.text


def test_a_request_to_sign_in_carries_the_theme_too():
    client = _app(theme=THEME)
    del client.headers["x-user"]
    for path in ("/", "/view/index", "/view/run/list"):
        answered = client.get(path)
        assert answered.status_code == 401
        assert "Office & Co" in elements(answered.text, "header")[0].text


@pytest.mark.parametrize(
    "path", ["/view/index", "/view/run/list", "/view/event/send", "/lost", "/closed"]
)
def test_the_operating_pages_and_a_refusal_link_the_pages_a_person_may_open(path):
    header = {a.attrs["href"] for a in elements(_app().get(path).text, "a")}
    assert {"/", "/receipts", "/view/index"} <= header
    assert "/closed" not in header


def test_a_system_that_names_no_theme_has_effective_s_and_no_footer():
    shown = _app().get("/").text
    assert EFFECTIVE.name in elements(shown, "header")[0].text
    assert not elements(shown, "footer")


@pytest.mark.parametrize(
    ("path", "marked"),
    [
        ("/", {"/": "page"}),
        ("/receipts", {"/receipts": "page"}),
        ("/receipts/7", {"/receipts": "true"}),
        ("/receipts/new", {"/receipts/new": "page"}),
        ("/view/run/list", {"/view/run/list": "true"}),
    ],
)
def test_the_header_marks_the_page_shown_or_the_one_it_is_listed_on(path, marked):
    shown = elements(_app().get(path).text, "a")
    found = {a.attrs["href"]: a.attrs["aria-current"] for a in shown if "aria-current" in a.attrs}
    assert found == marked


def test_a_system_s_page_loads_the_script_by_its_version_and_anyone_may_read_it():
    client = _app()
    (script,) = elements(client.get("/").text, "script")
    del client.headers["x-user"]
    answered = client.get(script.attrs["src"])
    assert answered.status_code == 200
    assert "immutable" in answered.headers["cache-control"]
    copied = ("htmx/htmx.min.js", "pages.js")
    assert answered.text == "".join(ASSETS.joinpath(one).read_text("utf-8") for one in copied)
    version = sha256(answered.content).hexdigest()[:12]
    assert script.attrs["src"] == f"/view/pages.js?v={version}"
    assert not elements(client.get("/view/index").text, "script")
