"""How the served pages look: Effective's own look, and a system's theme over it.

| layer              | gives                                                  | where             |
|--------------------|--------------------------------------------------------|-------------------|
| Oat (`PIN.txt`)    | how plain HTML elements look, through CSS variables    | `page_assets/oat` |
| Effective          | neutral colors, the pages' shell, and the shared parts | `pages.css` there |
| a system's `Theme` | its colors and type, its name and logo, its footer,    | `System(theme=)`  |
|                    | and whether its operating pages are `compact`          |                   |
| a page's `style`   | what that page alone needs                             | `Page.style`      |

Each row's CSS comes after the one above it. A theme's and a page's are in no cascade layer, so
either overrides Oat's and Effective's whatever its selector. A theme usually sets variables alone,
with `light-dark()` giving a color's value in each scheme:

    Theme("Effective", style=":root { --primary: light-dark(#2a7b7b, #6fb5b5); }")

| variable                                 | colors                                            |
|------------------------------------------|---------------------------------------------------|
| `--primary`, `--primary-foreground`      | the main button, the bars, and the phases' marks  |
| `--link`                                 | links                                             |
| `--band`, `--band-foreground`            | the header                                        |
| `--background`, `--foreground`, `--card` | the page, its text, and the boxes on it           |
| `--muted`, `--muted-foreground`          | a bar's track, and secondary text                 |
| `--border`, `--input`, `--ring`          | lines, a field's edge, and a field in focus       |
| `--warning`, `--danger`                  | what waits for someone, and what failed           |

The script a page loads is htmx, which answers a form in place; a page works without it.
"""

from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from importlib.resources import files

from tdom import Markup

ASSETS = files("effective") / "page_assets"

SHEETS = (
    "layers.css",
    "oat/01-theme.css",
    "oat/00-base.css",
    "oat/button.css",
    "oat/form.css",
    "oat/table.css",
    "oat/card.css",
    "oat/accordion.css",
    "pages.css",
)
"""What every page carries under its theme: the order of the layers, the parts of Oat the pages
use, and Effective's own."""


@dataclass(frozen=True)
class Theme:
    """A system's look: the `name` its header carries, the CSS that sets its colors and type
    (`style`), its `logo` as SVG, which is drawn in the header's text color, and the line
    its pages end with (`footer`). `compact` sets the operating pages closer together and smaller,
    over a wider window; the system's own pages stay as they are."""

    name: str
    style: str = ""
    logo: Markup | None = None
    footer: str = ""
    compact: bool = False


EFFECTIVE = Theme("Effective")
"""The look of a system that names none."""


SCRIPTS = ("htmx/htmx.min.js", "pages.js")
"""What a page whose forms are answered in place loads: htmx, and what the pages add to it."""


@cache
def stylesheets() -> tuple[str, ...]:
    """The CSS of `SHEETS`, in order."""
    return tuple(map(_read, SHEETS))


@cache
def compact() -> str:
    """The CSS a `compact` theme's operating pages carry after `stylesheets`."""
    return _read("compact.css")


@cache
def script() -> str:
    """The JavaScript of `SCRIPTS`, in order."""
    return "".join(map(_read, SCRIPTS))


@cache
def script_version() -> str:
    """What a page's address for the script carries, so a browser keeps each version it has read
    and reads a new one."""
    return sha256(script().encode()).hexdigest()[:12]


def _read(name: str) -> str:
    return ASSETS.joinpath(name).read_text(encoding="utf-8")


__all__ = ["EFFECTIVE", "Theme", "compact", "script", "script_version", "stylesheets"]
