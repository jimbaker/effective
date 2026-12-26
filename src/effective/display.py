"""How a person has the pages drawn in one browser: each setting is in a cookie of its own.

| setting   | a person chooses                                      | unless they choose          |
|-----------|-------------------------------------------------------|-----------------------------|
| `first`   | a run's graph as a drawing first, or as a table       | the drawing                 |
| `updates` | a page updates itself while work goes on, or when     | it updates itself           |
|           | they ask                                              |                             |
| `density` | the pages set apart (comfortable), or close (compact) | what the system's theme has |
| `scheme`  | light, or dark                                        | what their browser has      |

The settings are the browser's and not the person's, since what suits someone can depend on the
screen in front of them. Every system a server serves shares them. They hold no name and outlast a
logout. A cookie that holds anything else counts as no choice.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Literal, get_args

type First = Literal["drawing", "table"]
type Updates = Literal["itself", "asked"]
type Density = Literal["comfortable", "compact"]
type Scheme = Literal["light", "dark"]

COOKIE = "effective-display-"
"""What each setting's cookie is named, before the setting's own name. The pages' script writes the
one for `updates` too."""

KEPT_SECONDS = 365 * 24 * 60 * 60
"""How long a browser keeps a setting after it was last chosen."""


@dataclass(frozen=True)
class Display:
    """What a person chose, each `None` where they chose nothing."""

    first: First | None = None
    updates: Updates | None = None
    density: Density | None = None
    scheme: Scheme | None = None


CHOICES: Mapping[str, tuple[str, ...]] = {
    name: get_args(kind.__value__)
    for name, kind in (
        ("first", First),
        ("updates", Updates),
        ("density", Density),
        ("scheme", Scheme),
    )
}
"""The values a person can choose for each setting."""


def display_of(cookies: Mapping[str, str]) -> Display:
    """The settings a request's `cookies` hold."""
    return chosen_in({name: cookies.get(COOKIE + name, "") for name in CHOICES})


def chosen_in(given: Mapping[str, str]) -> Display:
    """The settings `given` by name, leaving out each value that is not one of its `CHOICES`."""
    held = {
        name: given.get(name) for name, offered in CHOICES.items() if given.get(name) in offered
    }
    # Each value is one of its field's, which a checker cannot see through a dict.
    return Display(**held)  # ty: ignore[invalid-argument-type]


def cookies_of(display: Display) -> dict[str, str | None]:
    """Each setting's cookie by name, with its value, or `None` for a cookie to delete."""
    return {COOKIE + one.name: getattr(display, one.name) for one in fields(display)}


__all__ = ["CHOICES", "COOKIE", "KEPT_SECONDS", "Display", "chosen_in", "cookies_of", "display_of"]
