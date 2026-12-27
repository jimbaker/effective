"""Where a person can go among the pages of a system, as data that a web page, or another client,
draws.

A client builds its navigation from the verbs a person is granted. Each place has a name to read,
the page it leads to, and the options to send.

| the place                       | how a person reaches it                                    |
|---------------------------------|------------------------------------------------------------|
| a list, or a form for an act    | from Admin, in the section of its noun (`sections`)        |
| the runs                        | from the bar too, on every page (`bar`)                    |
| a page about one run, or one of | from its row in a list (`links`), and from the other pages |
| another thing the system holds  | about it (`places_of`)                                     |
| the same, for a person granted  | from Admin, on a page that asks for its id                 |
| no list that gives its id       |                                                            |
| an act on the rows of a list    | from a button on the list (`rows_of`)                      |
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from effective.markdown import plain
from effective.operating import UNFINISHED, Verb

type Record = Mapping[str, Any]
"""One of a verb's records, as its page or a client reads it."""

INDEX = "index"
"""The page that lists the sections, which the bar calls Admin."""


@dataclass(frozen=True)
class Place:
    """A place: the `name` a person reads, the `verb` whose page it is (`INDEX` for Admin), the
    values of the options it is `asked` with, and whether the page `acts`, being a form that
    changes something when it is sent."""

    name: str
    verb: str
    asked: Mapping[str, str] = field(default_factory=dict)
    acts: bool = False


@dataclass(frozen=True)
class App:
    """A system that shares a server with others: the `path` it is served under, as `firm`, the
    `name` a person reads, and what it is `about`."""

    path: str
    name: str
    about: str = ""


@dataclass(frozen=True)
class Section:
    """What Admin shows for one `noun`: its `name`, what its first place holds, and its places, the
    list first, then what else can be read, then the acts."""

    noun: str
    name: str
    about: str
    places: tuple[Place, ...]


@dataclass(frozen=True)
class Heading:
    """A page's `title`, the place `above` it, and the places `beside` it. A client marks the place
    of the bar that the `noun` is under, and the place beside the page whose verb is the page's
    `verb`."""

    title: str
    above: Place | None = None
    beside: tuple[Place, ...] = ()
    noun: str = ""
    verb: str = ""


@dataclass(frozen=True)
class Opens:
    """A page about one thing: its `name`, the `verb` that answers it, the `option` that takes the
    thing's id, and the `field` of a record that holds the id."""

    name: str
    verb: str
    option: str
    field: str


OF_A_RUN = (
    Opens("Graph", "run graph", "task", "task_id"),
    Opens("Story", "run story", "task", "task_id"),
    Opens("Details", "run show", "task", "task_id"),
    Opens("History", "run history", "task", "task_id"),
    Opens("Ledger", "ledger show", "run", "run_id"),
    Opens("Cancel", "run cancel", "task", "task_id"),
)
"""The pages about one run."""

OF_A_WORKFLOW = (
    Opens("Details", "workflow show", "name", "name"),
    Opens("Runs", "run list", "workflow", "name"),
)
"""The pages about one workflow."""

ABOUT_RUNS = frozenset({"run", "ledger"})
"""The nouns whose pages about one thing are those of `OF_A_RUN`."""


def opened(granted: Sequence[Verb[Any]], noun: str) -> tuple[Opens, ...]:
    """The pages about one thing of a noun that the `granted` verbs answer:

    | the noun          | its pages                                                |
    |-------------------|----------------------------------------------------------|
    | `run` or `ledger` | those of `OF_A_RUN`                                      |
    | `workflow`        | those of `OF_A_WORKFLOW`                                 |
    | one with a `show` | that one, where its first positional option takes the id |
    | that takes an id  |                                                          |
    | any other         | none                                                     |
    """
    known = dict.fromkeys(ABOUT_RUNS, OF_A_RUN) | {"workflow": OF_A_WORKFLOW}
    shows = [
        Opens("Details", verb.name, verb.positional[0], verb.positional[0])
        for verb in granted
        if verb.noun == noun and verb.verb == "show" and verb.positional
    ]
    held = {verb.name for verb in granted}
    return tuple(one for one in known.get(noun, shows) if one.verb in held)


def places_of(granted: Sequence[Verb[Any]], noun: str, record: Record) -> tuple[Place, ...]:
    """The pages about the thing a `record` describes: those `opened` gives whose id the record
    holds. An act is among them only while the record is of an unfinished run."""
    acting = {verb.name for verb in granted if verb.acts}
    return tuple(
        Place(one.name, one.verb, {one.option: str(record[one.field])}, one.verb in acting)
        for one in opened(granted, noun)
        if record.get(one.field) is not None and (one.verb not in acting or _unfinished(record))
    )


def _unfinished(record: Record) -> bool:
    """Whether a record's `state` is one of an unfinished run."""
    state = record.get("state")
    return isinstance(state, str) and state in UNFINISHED


def links(granted: Sequence[Verb[Any]], verb: Verb[Any], record: Record) -> dict[str, Place]:
    """The place each field of a `record` leads to, on a page of `verb`'s records:

    | the field                     | leads to                                                 |
    |-------------------------------|----------------------------------------------------------|
    | `task_id`, and its `summary`  | the first there is of a page the task's id opens, an act |
    |                               | on an unfinished run, and the run's ledger               |
    | `run_id`                      | the run's ledger, from a page of other records           |
    | the id of the verb's own noun | the first page that id opens                             |
    """
    noun = "run" if verb.noun in ABOUT_RUNS else verb.noun
    found: dict[str, Place] = {}
    for about in dict.fromkeys(("run", noun)):
        fields = {one.verb: one.field for one in opened(granted, about)}
        for place in places_of(granted, about, record):
            found.setdefault(fields[place.verb], place)
    if record.get("task_id") is not None and (first := _first(found)) is not None:
        found |= {"task_id": first, "summary": first}
    if verb.noun == "ledger":
        found.pop("run_id", None)
    return found


def _first(found: Mapping[str, Place]) -> Place | None:
    return found.get("task_id") or found.get("run_id")


def rows_of(granted: Sequence[Verb[Any]], act: Verb[Any]) -> Verb[Any] | None:
    """The verb whose page has a button for `act`: the first granted that answers, for the act's
    own noun, with the records the act reads, as `approval list` answers with what an approval is
    given to. `None` is for an act with a form of its own, and for a verb that reads."""
    lists = (
        verb
        for verb in granted
        if act.acts and act.reads in verb.writes and not verb.acts and verb.noun == act.noun
    )
    return next(lists, None)


def label(verb: Verb[Any]) -> str:
    """The name of a place by what its verb does: `History` for one that reads, and `Start a run`
    for one that acts."""
    if not verb.acts:
        return verb.verb.capitalize()
    article = "an" if verb.noun[0] in "aeiou" else "a"
    return plain(t"{verb.verb.capitalize()} {article} {verb.noun}")


def plural(noun: str) -> str:
    """The name of a noun's section: `run` is Runs, `policy` is Policies, `key` is Keys, and
    `status` is Statuses."""
    name = noun.capitalize()
    if noun.endswith("y") and noun[-2:-1] not in "aeiou":
        return plain(t"{name.removesuffix('y')}ies")
    if noun.endswith(("s", "x", "ch", "sh")):
        return plain(t"{name}es")
    return plain(t"{name}s")


def sections(granted: Sequence[Verb[Any]]) -> tuple[Section, ...]:
    """What Admin shows a person: a section for each noun with a place, in the order the nouns are
    declared."""
    nouns = dict.fromkeys(verb.noun for verb in granted)
    found = ((noun, _verbs_of(granted, noun)) for noun in nouns)
    return tuple(
        Section(noun, plural(noun), _shows(verbs[0]), tuple(_place(granted, one) for one in verbs))
        for noun, verbs in found
        if verbs
    )


def _verbs_of(granted: Sequence[Verb[Any]], noun: str) -> list[Verb[Any]]:
    """The verbs of a noun with a place in its section, in the section's order:

    | the verb                                    | has a place                                  |
    |---------------------------------------------|----------------------------------------------|
    | opens one thing by its id                   | as a form that asks for the id, unless a     |
    |                                             | `list` they are granted holds an id that     |
    |                                             | opens a page of the section                  |
    | any other, with a button on a granted page  | none: its button is there                    |
    | (`rows_of`)                                 |                                              |
    | any other                                   | always                                       |

    The list is the noun's own, or `run list` for a noun about runs (`ABOUT_RUNS`)."""
    ways = {one.verb: one.field for one in opened(granted, noun)}
    verbs = [verb for verb in granted if verb.noun == noun]
    of = "run" if noun in ABOUT_RUNS else noun
    listed = any(
        field in model.model_fields
        for verb in granted
        if verb.noun == of and verb.verb == "list"
        for model in verb.writes
        for field in ways.values()
    )
    placed = [
        verb
        for verb in verbs
        if (not listed if verb.name in ways else rows_of(granted, verb) is None)
    ]
    return sorted(placed, key=lambda verb: (verb.acts, verb.name in ways, verb.verb != "list"))


def _place(granted: Sequence[Verb[Any]], verb: Verb[Any]) -> Place:
    """A verb's place in its section, by its name:

    | the verb                     | its name                    |
    |------------------------------|-----------------------------|
    | acts                         | what it does (`label`)      |
    | answers a page about a thing | the page's name in `opened` |
    | any other `list` or `show`   | the section's name          |
    | any other that reads         | what it does (`label`)      |
    """
    ways = {one.verb: one.name for one in opened(granted, verb.noun)}
    if verb.acts:
        return Place(label(verb), verb.name, {}, acts=True)
    if verb.name in ways:
        return Place(ways[verb.name], verb.name)
    return Place(plural(verb.noun) if verb.verb in {"list", "show"} else label(verb), verb.name)


def _shows(verb: Verb[Any]) -> str:
    """What a place holds, from the first line of its verb's help: `list runs, newest first` is
    Runs, newest first."""
    return sentence(verb.about.removeprefix("list ").removeprefix("show "))


def sentence(text: str) -> str:
    """`text` with a capital first letter."""
    return text.replace(text[:1], text[:1].upper(), 1)


def bar(granted: Sequence[Verb[Any]]) -> tuple[Place, ...]:
    """The places every page leads to, after the system's own pages:

    | the person is granted | the places      |
    |-----------------------|-----------------|
    | `run list`            | Runs, and Admin |
    | other verbs           | Admin           |
    | no verb               | none            |
    """
    runs = [Place(plural(verb.noun), verb.name) for verb in granted if verb.name == "run list"]
    return (*runs, Place("Admin", INDEX)) if granted else ()


def in_bar(places: Sequence[Place], noun: str) -> Place | None:
    """The place of the bar that a page about a `noun` is under: Runs for a run or a ledger, where
    the bar has it, and otherwise Admin. `None` is for an empty bar."""
    of_runs = [one for one in places if one.verb != INDEX and noun in ABOUT_RUNS]
    return next(iter(of_runs), places[-1] if places else None)


def heading(granted: Sequence[Verb[Any]], verb: Verb[Any], record: Record | None) -> Heading:
    """What stands over the page `verb` answers:

    | the page                     | its title             | above it | beside it            |
    |------------------------------|-----------------------|----------|----------------------|
    | about the thing in `record`, | the record's summary, | its list | the pages about it   |
    | or an act on it              | workflow, or id, the  |          |                      |
    |                              | first it has          |          |                      |
    | about a thing still to be    | the noun              | its list | nothing              |
    | named (`record` is `None`)   |                       |          |                      |
    | an act on the rows of a list | what it does          | the list | nothing              |
    | any other                    | its name in Admin     | Admin    | its section's places |

    Admin stands above a page whose list the person is not granted. A ledger's list is the runs.
    The list of runs, and what is beside it, have nothing above them, since the bar leads to
    them."""
    if verb.name in {one.verb for one in opened(granted, verb.noun)}:
        return _of_one(granted, verb, record)
    if (rows := rows_of(granted, verb)) is not None:
        return Heading(label(verb), _place(granted, rows), (), verb.noun, verb.name)
    places = next((one.places for one in sections(granted) if one.noun == verb.noun), ())
    above = None if verb.noun == "run" else Place("Admin", INDEX)
    return Heading(_place(granted, verb).name, above, places, verb.noun, verb.name)


def trail(over: Heading) -> tuple[str, ...]:
    """The names that tell a page from every other, the page's own first, for the title a browser's
    tab, its history, and a screen reader give it:

    | the page                    | its names                                                |
    |-----------------------------|----------------------------------------------------------|
    | one of several about a      | its name among them, then the thing's: `Ledger`, then    |
    | thing                       | `settle INV-1 with ann`                                  |
    | about a thing still to be   | its verb's, then its section's: `Run history`, then      |
    | named                       | `Runs`                                                   |
    | any other                   | its own, its section's, and that of the place above it:  |
    |                             | `Compare`, then `Runs`                                   |
    """
    here = next((one.name for one in over.beside if one.verb == over.verb), over.title)
    if here != over.title:
        return here, over.title
    section = plural(over.noun) if over.noun else over.title
    above = section if over.above is None else over.above.name
    unnamed = over.title == over.noun.capitalize()
    own = over.verb.capitalize() if unnamed else over.title
    return tuple(dict.fromkeys((own, section, above)))


def _of_one(granted: Sequence[Verb[Any]], verb: Verb[Any], record: Record | None) -> Heading:
    noun = "run" if verb.noun in ABOUT_RUNS else verb.noun
    lists = [_place(granted, one) for one in granted if one.noun == noun and one.verb == "list"]
    above = lists[0] if lists else Place("Admin", INDEX)
    if record is None:
        return Heading(verb.noun.capitalize(), above, (), verb.noun, verb.name)
    (field, *_) = [one.field for one in opened(granted, verb.noun) if one.verb == verb.name]
    title = record.get("summary") or record.get("workflow") or record[field]
    beside = places_of(granted, verb.noun, record)
    return Heading(str(title), above, beside, verb.noun, verb.name)


__all__ = [
    "INDEX",
    "OF_A_RUN",
    "App",
    "Heading",
    "Opens",
    "Place",
    "Record",
    "Section",
    "bar",
    "heading",
    "in_bar",
    "label",
    "links",
    "opened",
    "places_of",
    "plural",
    "rows_of",
    "sections",
    "sentence",
    "trail",
]
