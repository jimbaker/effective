"""How a person decides a request on the pages: by its button, and then on the page that asks them
to confirm."""

from _html import elements, one
from fastapi.testclient import TestClient
from httpx2 import Response


def confirming(asked: Response) -> tuple[str, dict[str, list[str]]]:
    """Where the form of a page that asks for confirmation posts, and what it sends."""
    assert asked.status_code == 200, asked.text
    held: dict[str, list[str]] = {}
    for field in elements(asked.text, "input"):
        assert field.attrs["type"] == "hidden"
        held.setdefault(field.attrs["name"], []).append(field.attrs["value"])
    form = one(asked.text, "form", method="post", **{"data-confirm": ""})
    return form.attrs["action"], held


def decide(client: TestClient, act: str, sent: dict[str, str], **headers: str) -> Response:
    """The answer to `act` once the person confirms it, before any redirect."""
    asked = client.post(act, data=sent, headers=headers)
    to, held = confirming(asked)
    return client.post(to, data=held, headers=headers, follow_redirects=False)
