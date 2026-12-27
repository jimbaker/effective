"""The parts a system's own page is made of: figures to act on, totals as bars, the runs in each
phase of the work, and one run's path through the phases.

| part         | shows                                                                           |
|--------------|---------------------------------------------------------------------------------|
| `tiles`      | a few figures, each with what it counts, and a link to what it counts           |
| `bars`       | one measure over the members of one group, each bar labeled with its amount     |
| `phase_map`  | each phase in order, with how many runs reached it, wait in it, and failed      |
| `phase_path` | each phase one run passed, and what the system says happened there              |
| `read_again` | buttons that pause and ask for updates, while something on the page goes on     |

Each gives a template for a page's body (`effective.operating_api.Page`). It says in words whatever
it also shows by color or length, and only `read_again` needs the script. `effective.theme` styles
them, for light and dark and for a phone.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from string.templatelib import Template

from effective.markdown import plain
from effective.operating import PhaseCounts, PhaseRecord


def read_again(here: str) -> Template:
    """What asks for the page at `here` again every five seconds and shows it in place. A page
    holds it only while something it shows is under way. What a person does on the page comes
    first: it ends a reading under way, and holds off the next until it is answered.

    Place it near the top of the page. The script shows its buttons, which pause the page in this
    browser until a person resumes it, and read it once while it is paused. When what the first
    `data-standing` in `main` says has changed on the page read again, a status message says so."""
    return t"""<div data-refresh hx-get={here} hx-trigger="every 5s" hx-push-url="false"
    hx-sync="closest main:abort"><button type="button" id="pause" hidden>Pause updates</button>
    <button type="button" id="update-now" hidden>Update now</button></div>"""


@dataclass(frozen=True)
class Tile:
    """A figure, as a person reads it, and what it counts; `urgent` marks one that asks someone to
    act."""

    figure: str
    counts: str
    href: str | None = None
    urgent: bool = False


def tiles(shown: Sequence[Tile]) -> Template:
    return t'<div class="tiles">{[_tile(tile) for tile in shown]}</div>'


def _tile(tile: Tile) -> Template:
    said = t"<b>{tile.figure}</b> {tile.counts}"
    held = said if tile.href is None else t"<a href={tile.href}>{said}</a>"
    return t"<div class={'tile urgent' if tile.urgent else 'tile'}>{held}</div>"


@dataclass(frozen=True)
class Bar:
    """A member of a group: its measure, which sets the bar's length, and the measure as a person
    reads it."""

    member: str
    measure: float
    said: str
    href: str | None = None


def bars(heading: str, shown: Sequence[Bar]) -> Template:
    """One group's bars, each as long as its share of the longest. A measure below zero draws no
    bar; its label still says it. Several groups sit side by side in a `<div class="groups">`."""
    longest = max((bar.measure for bar in shown), default=0)
    return t"""<section class="bars"><h3>{heading}</h3><ul>{
        [_bar(bar, longest) for bar in shown]
    }</ul></section>"""


def _bar(bar: Bar, longest: float) -> Template:
    share = max(0.0, bar.measure / longest) if longest > 0 else 0.0
    percent = round(share * 100, 1)
    member = bar.member if bar.href is None else t"<a href={bar.href}>{bar.member}</a>"
    width = plain(t"width: {percent}%")
    drawn = t"<i style={width}></i>" if share else ""
    return t"""<li><span>{member}</span><i aria-hidden="true">{drawn}</i>
    <span>{bar.said}</span></li>"""


def phase_map(
    order: Sequence[str],
    counted: PhaseCounts,
    link: Callable[[str], str | None] = lambda _phase: None,
) -> Template:
    """The phases `order` names, numbered, with how many runs `counted` found in each, and then
    any phase it counted that `order` leaves out; `link` gives the address of a phase's runs. A
    failed run is said to have failed after the phase it last recorded an op in, since the op that
    failed is recorded nowhere."""
    drawn = [
        _phase(name, counted.phases.get(name, PhaseRecord()), link(name))
        for name in dict.fromkeys((*order, *counted.phases))
    ]
    return t'<ol class="phases">{drawn}</ol>'


def _phase(name: str, runs: PhaseRecord, href: str | None) -> Template:
    named = name if href is None else t"<a href={href}>{name}</a>"
    waits, fails = len(runs.waiting), len(runs.failed)
    waiting = t'<span class="waiting">{waits} waiting</span>' if waits else ""
    failed = t'<span class="failed">{fails} failed after it</span>' if fails else ""
    return t"<li><h3>{named}</h3><b>{len(runs.reached)}</b> {waiting} {failed}</li>"


@dataclass(frozen=True)
class Passed:
    """A phase a run reached, and what the system says happened there; `state` is the run's
    when it is still there, as `waiting` or `failed`."""

    phase: str
    said: Template | str
    state: str | None = None


def phase_path(shown: Sequence[Passed]) -> Template:
    return t'<ol class="path">{[_passed(one) for one in shown]}</ol>'


def _passed(one: Passed) -> Template:
    state = "" if one.state is None else t" <span class={one.state}>{one.state}</span>"
    return t"<li><h3>{one.phase}{state}</h3><div>{one.said}</div></li>"


__all__ = [
    "Bar",
    "Passed",
    "Tile",
    "bars",
    "phase_map",
    "phase_path",
    "read_again",
    "tiles",
]
