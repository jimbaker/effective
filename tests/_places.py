"""Which pages a person reaches from a server's first page by its links, as a reader would."""

from collections import deque
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urljoin, urlsplit

from _html import elements
from fastapi.testclient import TestClient


@dataclass
class Reached:
    """What following links from one page finds: the `clicks` to each page, by the address that
    answered with it, the status of each address `refused`, the paths the pages' buttons post
    to (`acts`), and the paths each page's title is on (`titled`)."""

    clicks: dict[str, int] = field(default_factory=dict)
    refused: dict[str, int] = field(default_factory=dict)
    acts: set[str] = field(default_factory=set)
    titled: dict[str, set[str]] = field(default_factory=dict)

    @property
    def shared(self) -> dict[str, set[str]]:
        """The titles that pages at several paths have."""
        return {title: paths for title, paths in self.titled.items() if len(paths) > 1}

    @property
    def paths(self) -> set[str]:
        return {urlsplit(address).path for address in self.clicks}


def reached(client: TestClient, first: str, most: int = 400) -> Reached:
    """What `client` reaches from `first` by links on its own host, the nearest first. It fails
    past `most` addresses, which a small store's pages stay under."""
    found, waiting, seen = Reached(), deque([(first, 0)]), {first}
    while waiting:
        asked, clicks = waiting.popleft()
        assert len(seen) <= most, asked
        answer = client.get(asked)
        if answer.status_code != 200:
            found.refused[asked] = answer.status_code
            continue
        landed = urlsplit(str(answer.url))._replace(scheme="", netloc="", fragment="").geturl()
        found.clicks.setdefault(landed, clicks)
        for title in elements(answer.text, "title")[:1]:
            found.titled.setdefault(title.text, set()).add(answer.url.path)
        found.acts |= {
            one.attrs["formaction"]
            for one in elements(answer.text, "button")
            if "formaction" in one.attrs
        }
        for link in elements(answer.text, "a"):
            to = urlsplit(urljoin(str(answer.url), link.attrs["href"]))
            address = to._replace(scheme="", netloc="", fragment="").geturl()
            if to.hostname == answer.url.host and address not in seen and not _choosing(to.query):
                seen.add(address)
                waiting.append((address, clicks + 1))
    return found


def _choosing(query: str) -> bool:
    """Whether an address is a choice of steps on a run's page, which every subset of its steps
    has: a crawl passes over them."""
    return not {"pick", "only"}.isdisjoint(parse_qs(query))
