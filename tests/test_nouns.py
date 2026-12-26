"""A noun's verbs, declared as functions: what the decorator reads from a function, the verb it
mounts, and what it refuses at declaration."""

from collections.abc import Callable
from pathlib import Path
from string.templatelib import Template
from typing import Literal

import pytest
from _office import office_store, spawn_office
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from effective import cli, nouns, operating
from effective.cli import CommandDeclaredTwice, FlagCollision, NotACommandName
from effective.command import Records, Refusal, Report, Said
from effective.command import run as run_command
from effective.config.combinator import Mistyped, Undeclared
from effective.markdown import markdown
from effective.nouns import (
    ActsContradicted,
    ActsUnsaid,
    ConfirmsReading,
    ContextReserved,
    KindUnnamed,
    NotOptions,
    Noun,
    OfAnotherNoun,
    StreamUnselected,
    Uncallable,
    Undescribed,
    Undocumented,
    UnknownContext,
    Unprovided,
    UnreadReturn,
    UnreadWrites,
    WritesContradicted,
    WritesOmitted,
)
from effective.operating import Acting, Describe, NotAVerbName, QueueOptions, Surface


def _named(verbs, name: str):
    (found,) = [verb for verb in verbs if verb.name == name]
    return found


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_run_list_lists_each_run_in_the_system_s_words(kind, tmp_path: Path):
    def described(record) -> str:
        return f"about {record.task_name}"

    with office_store(kind, tmp_path) as (engine, url, queue):
        spawn_office(engine)
        chosen = operating.RunsListed(store=url, queue=queue)
        listed = _named(nouns.verbs(describe=described), "run list").does(chosen, Surface(str))
        assert isinstance(listed, Records)
        assert isinstance(listed.found, list)
        assert {found.summary for found in listed.found} == {"about write-off", "about note"}


class Note(BaseModel):
    kind: Literal["note"] = "note"
    text: str


class Writing(QueueOptions):
    model_config = ConfigDict(use_attribute_docstrings=True)
    text: str = "-"
    """The note, or `-` to read notes from the stream, one JSON record a line."""


def kept(text: str) -> Note:
    return Note(text=text)


notes = Noun("note", "the notes a test keeps")


@notes.verb("note write", calls=kept, accepts=Note, acts=True, positional=("text",))
def written(chosen: Writing, surface: Surface) -> list[Note] | Refusal:
    """Write notes, from the stream when the text is `-`."""
    if chosen.text == "-":
        return [Note.model_validate_json(line) for line in surface.stream().splitlines()]
    if not chosen.text.strip():
        return Refusal("write a note with some text in it")
    return [kept(chosen.text)]


@notes.verb("note first", calls=kept, acts=False)
def first(chosen: Writing) -> Note:
    """The first note the text would write."""
    return kept(chosen.text)


@notes.verb("note all", calls=kept, acts=False)
def every(chosen: Writing) -> tuple[Note, ...]:
    """Every note the text would write, one a word."""
    return tuple(kept(word) for word in chosen.text.split())


@notes.verb("note partly", calls=kept, writes=(Note,), acts=False)
def partly(chosen: Writing) -> Records:
    """Write the first word's note, and refuse the rest."""
    (head, *_) = chosen.text.split()
    return Records([kept(head)], refused=Refusal("one note at a time"))


def test_a_declared_function_is_returned_as_written():
    chosen = Writing(store="notes.db", text="paid")
    assert written(chosen, Surface(str)) == [Note(text="paid")]


def test_a_noun_s_verbs_are_named_and_described_from_its_functions():
    write = _named(notes.verbs({}), "note write")
    assert (write.about, write.model, write.calls) == (
        "write notes, from the stream when the text is `-`",
        Writing,
        kept,
    )
    assert (write.writes, write.reads, write.positional, write.acts) == (
        (Note,),
        Note,
        ("text",),
        True,
    )


@pytest.mark.parametrize(
    ("verb", "text", "stream", "said"),
    [
        (
            "note write",
            "-",
            '{"text": "a"}\n{"text": "b"}\n',
            Records([Note(text="a"), Note(text="b")], "json"),
        ),
        ("note write", " ", "", Refusal("write a note with some text in it")),
        ("note first", "paid", "", Records(Note(text="paid"), "json")),
        ("note all", "a b", "", Records([Note(text="a"), Note(text="b")], "json")),
        (
            "note partly",
            "a b",
            "",
            Records([Note(text="a")], "json", refused=Refusal("one note at a time")),
        ),
    ],
)
def test_a_verb_writes_what_its_function_returns(verb, text, stream, said: Said):
    chosen = Writing(store="notes.db", text=text, format="json")
    assert _named(notes.verbs({}), verb).does(chosen, Surface(lambda: stream)) == said


def test_a_verb_whose_context_is_not_provided_is_not_mounted():
    held = Noun("held", "what a registration holds")

    @held.verb("held list", calls=kept, acts=False)
    def listed(chosen: Writing, register: operating.Registration) -> Note:
        """List what the registration holds."""
        return kept(chosen.text)

    assert held.verbs({}) == ()
    assert [
        verb.name for verb in held.verbs({operating.Registration: lambda: lambda engine: None})
    ] == ["held list"]


class Explained(QueueOptions):
    """The options' own account, which a verb's help leaves out."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    text: str = ""
    """The note."""


def test_a_verb_s_help_is_its_function_s_docstring(capsys, monkeypatch):
    explained = Noun("explained", "notes explained")

    @explained.verb("explained show", calls=kept, acts=False)
    def shown(chosen: Explained) -> Note:
        """Show the note.

        The note holds the text given."""
        return kept(chosen.text)

    monkeypatch.setenv("COLUMNS", "200")
    entries = operating.entries(explained.verbs({}), {"explained": explained.about})
    entries["explained"].command(["show", "--help"])
    shown_by_help = capsys.readouterr().out
    assert "The note holds the text given." in shown_by_help
    assert "The options' own account" not in shown_by_help


type Described = Describe | None
type Description = Described
type Told = Describe
type Retold = Told
type Nothing = None


def test_a_verb_s_context_is_given_by_its_type_through_an_alias_as_mounted():
    told = Noun("told", "what a system's words tell")

    @told.verb("told show", calls=kept, acts=False)
    def shown(chosen: Writing, describe: Description) -> Note:
        """Show the note in the system's words."""
        return kept("in its words" if describe else chosen.text)

    provided: dict[object, Callable[[], object]] = {
        Describe | None: lambda: lambda record: record.task_name
    }
    (mounted,) = told.verbs(provided)
    provided.clear()
    said = mounted.does(Writing(store="notes.db", text="paid"), Surface(str))
    assert said == Records(Note(text="in its words"), None)


def test_a_context_type_is_found_through_an_alias_in_an_optional_type():
    told = Noun("retold", "what a system's words retell")

    @told.verb("retold show", calls=kept, acts=False)
    def shown(chosen: Writing, describe: Retold | Nothing) -> Note:
        """Show the note in the system's words."""
        return kept("in its words" if describe else chosen.text)

    (mounted,) = told.verbs({Describe | None: lambda: lambda record: "said"})
    said = mounted.does(Writing(store="notes.db", text="paid"), Surface(str))
    assert said == Records(Note(text="in its words"), None)


def test_a_verb_s_config_is_read_once_when_declared():
    (first_mount, *_), (second_mount, *_) = notes.verbs({}), notes.verbs({})
    assert first_mount.config is second_mount.config


class Bare(BaseModel):
    store: str
    """A SQLite file's path."""
    shown: str = ""


class Storeless(BaseModel):
    model_config = ConfigDict(use_attribute_docstrings=True)
    shown: str = ""
    """What to show."""


class Signing(Acting):
    model_config = ConfigDict(use_attribute_docstrings=True)
    text: str = ""
    """The note."""


def _signed(chosen: Signing) -> Note:
    """Sign the note."""
    return kept(chosen.text)


def _read_stored(chosen: Writing) -> Note:
    """Count the store's runs as a note."""
    return kept(str(len(operating.runs(chosen.store))))


def _read_alone(chosen: Storeless) -> Note:
    """Show the note."""
    return kept(chosen.shown)


@pytest.mark.parametrize(
    ("function", "chosen", "acts", "said"),
    [
        (_signed, Signing(store="notes.db", text="a"), True, Refusal("name who acts with --by")),
        (_read_stored, Writing(store="/nowhere/notes.db"), False, Refusal),
        (_read_alone, Storeless(shown="a"), False, Records(Note(text="a"), None)),
    ],
    ids=["acting", "over a store", "over no store"],
)
def test_a_verb_s_options_choose_its_guard(function, chosen, acts, said):
    probe = Noun("probe", "a noun for probing")
    probe.verb("probe show", calls=kept, acts=None if acts else False)(function)
    (mounted,) = probe.verbs({})
    answered = mounted.does(chosen, Surface(str))
    assert mounted.acts is acts
    assert isinstance(answered, said) if isinstance(said, type) else answered == said


class Kinded(BaseModel):
    kind: str


@pytest.mark.parametrize("model", [Storeless, Kinded])
def test_a_stream_of_records_of_no_one_kind_is_refused_by_the_model_s_name(model):
    refused = Surface(lambda: "[]").records(model)
    assert isinstance(refused, Refusal)
    assert isinstance(refused.text, Template)
    (named, _) = refused.text.interpolations
    assert named.value == model.__name__


class Mapped(QueueOptions):
    model_config = ConfigDict(use_attribute_docstrings=True)
    flags: dict[str, str] = Field(default_factory=dict)
    """Flags, by name."""


def _clock(chosen: Writing, clock: float) -> Note:
    """Show the note at a time."""
    return kept(chosen.text)


def _untyped(chosen: Writing, clock) -> Note:
    """Show the note at a time."""
    return kept(chosen.text)


def _counted(chosen: int) -> Note:
    """Show the note numbered so."""
    return kept(str(chosen))


def _keyword(*, chosen: Writing) -> Note:
    """Show the note."""
    return kept(chosen.text)


def _positional_context(chosen: Writing, surface: Surface, /) -> Note:
    """Show the note."""
    return kept(chosen.text)


def _starred(chosen: Writing, *surface: Surface) -> Note:
    """Show the note."""
    return kept(chosen.text)


async def _awaited(chosen: Writing) -> Note:
    """Show the note."""
    return kept(chosen.text)


def _undocumented(chosen: Writing) -> Note:
    return kept(chosen.text)


def _unread(chosen: Writing) -> Said:
    """Say nothing."""
    return None


type Loop = Loop | Report
"""An alias that names itself, which names no answer."""


def _looped(chosen: Writing) -> Loop:
    """Nothing a verb can answer with."""
    return Report(t"")


def _looped_list(chosen: Writing) -> list[Loop]:
    """Nothing a verb can answer with."""
    return []


def _open_list(chosen: Writing) -> list[Note | BaseModel]:
    """Notes, and records of a kind the annotation does not name."""
    return [kept(chosen.text)]


def _texted_only(chosen: Writing) -> Report:
    """The note, as text."""
    return Report(t"{chosen.text}")


def _any_model(chosen: Writing) -> BaseModel:
    """A record of no kind the annotation names."""
    return kept(chosen.text)


def _bundled(chosen: Writing) -> Records | Refusal:
    """The note, in records the annotation does not name."""
    return Records([kept(chosen.text)])


def _bare(chosen: Bare) -> Note:
    """Show the note."""
    return kept(chosen.shown)


# ty refuses the cycle these aliases make; the decorator refuses it too, for code no checker reads.
type Looped = Circled  # ty: ignore[cyclic-type-alias-definition]
type Circled = Looped  # ty: ignore[cyclic-type-alias-definition]


def _cyclic(chosen: Writing, describe: Looped) -> Note:
    """Show the note."""
    return kept(chosen.text)


def _storeless(chosen: Storeless) -> Note:
    """Show the note."""
    return kept(chosen.shown)


def _mapped(chosen: Mapped) -> Note:
    """Show the flags as a note."""
    return kept(str(chosen.flags))


def _texted(chosen: Writing) -> Note | str:
    """Show the note, or its text."""
    return chosen.text


def _nested(chosen: Writing) -> list[list[Note]]:
    """Show the notes, in rows."""
    return [[kept(chosen.text)]]


class Other(BaseModel):
    kind: Literal["other"] = "other"


type Noted = Note


def _several(chosen: Writing) -> list[Note | Other]:
    """Show the note, and another record."""
    return [kept(chosen.text), Other()]


def _aliased(chosen: Writing) -> list[Noted]:
    """Show the note."""
    return [kept(chosen.text)]


def _paired(chosen: Writing) -> tuple[Note, Other]:
    """Show the note, and another record."""
    return kept(chosen.text), Other()


@pytest.mark.parametrize(
    ("function", "writes"),
    [(_several, (Note, Other)), (_aliased, (Note,)), (_paired, (Note, Other))],
)
def test_a_list_or_tuple_of_several_kinds_of_record_writes_each(function, writes):
    probe = Noun("probe", "a noun for probing")
    probe.verb("probe show", calls=kept, acts=False)(function)
    (mounted,) = probe.verbs({})
    assert mounted.writes == writes


def _starred_options(*chosen: Writing) -> Note:
    """Show the note."""
    return kept(chosen[0].text)


def _keyed_context(chosen: Writing, **surface: Surface) -> Note:
    """Show the note."""
    return kept(chosen.text)


def _generated(chosen: Writing) -> Note:  # ty: ignore[invalid-return-type]
    """Show the note."""
    yield kept(chosen.text)


async def _generated_later(chosen: Writing) -> Note:  # ty: ignore[invalid-return-type]
    """Show the note."""
    yield kept(chosen.text)


def _nothing_taken() -> Note:
    """Show a note."""
    return kept("")


def _unannotated(chosen: Writing):
    """Show the note."""
    return kept(chosen.text)


@pytest.mark.parametrize(
    ("function", "options", "refused"),
    [
        (_clock, {}, UnknownContext),
        (_untyped, {}, UnknownContext),
        (_counted, {}, NotOptions),
        (_keyword, {}, NotOptions),
        (_positional_context, {}, Uncallable),
        (_starred, {}, Uncallable),
        (_awaited, {}, Uncallable),
        (_undocumented, {}, Undocumented),
        (_unread, {}, UnreadWrites),
        (_unread, {"writes": ()}, WritesOmitted),
        (_bundled, {"writes": ()}, WritesOmitted),
        (_open_list, {}, WritesOmitted),
        (_open_list, {"writes": (Note, BaseModel)}, KindUnnamed),
        (_any_model, {"writes": (BaseModel,)}, KindUnnamed),
        (_texted_only, {"writes": (BaseModel,)}, KindUnnamed),
        (first, {"writes": (Note, BaseModel)}, KindUnnamed),
        (_looped, {}, UnreadReturn),
        (_looped_list, {}, UnreadReturn),
        (_bare, {}, Undescribed),
        (_cyclic, {}, UnknownContext),
        (_signed, {"acts": False}, ActsContradicted),
        (first, {"acts": None}, ActsUnsaid),
        (first, {"confirms": True}, ConfirmsReading),
        (_mapped, {}, Mistyped),
        (_texted, {}, UnreadReturn),
        (_nested, {}, UnreadReturn),
        (_unannotated, {}, UnreadReturn),
        (first, {"positional": ("txt",)}, Undeclared),
        (first, {"positional": ("text", "text")}, FlagCollision),
        (first, {"accepts": Note}, StreamUnselected),
        (first, {"writes": (Other,)}, WritesContradicted),
        (_several, {"writes": (Note, BaseModel)}, KindUnnamed),
        (first, {"roles": "auditor"}, ValidationError),
        (_starred_options, {}, NotOptions),
        (_keyed_context, {}, Uncallable),
        (_generated, {}, Uncallable),
        (_generated_later, {}, Uncallable),
        (_nothing_taken, {}, NotOptions),
    ],
)
def test_a_verb_the_decorator_cannot_read_is_refused_at_declaration(function, options, refused):
    with pytest.raises(refused):
        Noun("probe", "a noun for probing").verb(
            "probe show", calls=kept, **({"acts": False} | options)
        )(function)


def test_a_noun_refuses_a_verb_declared_twice():
    twice = Noun("twice", "a noun for declaring twice")
    twice.verb("twice show", calls=kept, acts=False)(first)
    with pytest.raises(CommandDeclaredTwice):
        twice.verb("twice show", calls=kept, acts=False)(first)


@pytest.mark.parametrize(
    ("name", "refused"),
    [("note show", OfAnotherNoun), ("probe", NotAVerbName), ("probe Show", NotAVerbName)],
)
def test_a_verb_named_other_than_by_its_noun_and_a_verb_is_refused(name, refused):
    with pytest.raises(refused):
        Noun("probe", "a noun for probing").verb(name, calls=kept, acts=False)(first)


def test_a_noun_named_other_than_by_a_command_name_is_refused():
    with pytest.raises(NotACommandName):
        Noun("bad word", "a noun of two words")


def test_the_registry_mounts_the_run_noun_s_verbs_from_it(monkeypatch):
    mounted = {verb.name for verb in nouns.verbs()}
    declared = {verb.name for verb in nouns.run.verbs({operating.Describe | None: lambda: None})}
    monkeypatch.setattr(nouns, "NOUNS", tuple(n for n in nouns.NOUNS if n is not nouns.run))
    assert mounted - {verb.name for verb in nouns.verbs()} == declared


def test_the_registry_refuses_a_name_two_nouns_declare():
    again = Noun("run", "the runs, declared again")
    again.verb("run show", calls=kept, acts=False)(first)
    with pytest.raises(CommandDeclaredTwice):
        nouns.verbs(nouns=(again,))


def test_the_registry_lists_each_noun_by_what_it_declares_it_holds():
    assert nouns.commands()["run"].help == nouns.run.about


def test_a_verb_s_roles_grant_it_in_a_deployment_s_default_roles(monkeypatch):
    noted = Noun("noted", "notes a role reads")
    noted.verb("noted show", calls=kept, acts=False, roles=(nouns.AUDITOR, "clerk"))(first)
    monkeypatch.setattr(nouns, "NOUNS", (noted,))
    granted = nouns.default_roles()
    assert granted[nouns.AUDITOR] == granted["clerk"] == ("noted show",)
    assert granted[nouns.MANAGER] == ()


@pytest.mark.parametrize("named", [(), (nouns.ADMIN,)], ids=["no role", "admin"])
def test_an_admin_is_granted_each_verb_once_whichever_roles_it_names(named):
    noted = Noun("noted", "notes a system keeps")
    noted.verb("noted show", calls=kept, acts=False, roles=named)(first)
    every = [verb.name for verb in nouns.verbs(lambda _engine: None, nouns=(noted,))]
    assert sorted(nouns.default_roles((noted,))[nouns.ADMIN]) == sorted(every)


class Shelf:
    """What a system provides its verbs: here, a count of the times it was asked for."""

    def __init__(self) -> None:
        self.asked = 0


def test_a_system_s_verb_takes_what_the_system_provides_each_time_it_is_called():
    shelved = Noun("shelf", "a shelf a system provides", takes=(Shelf,))

    @shelved.verb("shelf show", calls=kept, acts=False)
    def shown(chosen: Writing, shelf: Shelf) -> Note:
        """The note, and how often the shelf was asked for."""
        shelf.asked += 1
        return Note(text=f"{chosen.text} {shelf.asked}")

    held = Shelf()
    (verb,) = [
        one
        for one in nouns.verbs(nouns=(shelved,), provides={Shelf: lambda: held})
        if one.name == "shelf show"
    ]
    for _ in range(2):
        verb.does(Writing(store="s.db", text="seen"), Surface(str))
    assert held.asked == 2


def test_a_verb_takes_only_what_its_noun_says_a_system_provides():
    with pytest.raises(UnknownContext):
        Noun("shelf", "a shelf").verb("shelf show", calls=kept, acts=False)(_shelved)


def _shelved(chosen: Writing, shelf: Shelf) -> Note:
    """The note."""
    return kept(chosen.text)


def test_a_verb_takes_one_of_what_its_system_provides_for_each_call():
    """Two parameters of one type see the same value, and the next call a fresh one."""
    shelved = Noun("shelf", "a shelf a system provides", takes=(Shelf,))

    @shelved.verb("shelf show", acts=False)
    def shown(chosen: Writing, shelf: Shelf, again: Shelf) -> Note:
        """Whether both are one shelf."""
        return Note(text=str(shelf is again))

    made: list[Shelf] = []
    (verb, *_) = nouns.verbs(
        nouns=(shelved,), provides={Shelf: lambda: made.append(Shelf()) or made[-1]}
    )
    for _ in range(2):
        assert verb.does(Writing(store="s.db"), Surface(str)) == Records(Note(text="True"), None)
    assert len(made) == 2


@pytest.mark.parametrize("kind", [operating.Registration, Describe | None, Surface])
def test_a_system_provides_none_of_what_the_mount_gives(kind):
    with pytest.raises(ContextReserved):
        nouns.verbs(nouns=(), provides={kind: lambda: None})
    with pytest.raises(ContextReserved):
        Noun("shelf", "a shelf", takes=(kind,))


def test_a_system_s_verb_renders_itself_unless_it_names_what_it_calls():
    shelved = Noun("shelf", "a shelf a system provides", takes=(Shelf,))
    shelved.verb("shelf show", acts=False)(_shelved)
    (verb, *_) = nouns.verbs(nouns=(shelved,), provides={Shelf: Shelf})
    assert verb.calls is _shelved


def test_a_mount_that_does_not_provide_what_a_noun_takes_is_refused():
    shelved = Noun("shelf", "a shelf a system provides", takes=(Shelf,))
    shelved.verb("shelf show", calls=kept, acts=False)(_shelved)
    with pytest.raises(Unprovided):
        nouns.verbs(nouns=(shelved,))


def test_a_system_s_noun_is_listed_before_effective_s():
    """A person reading a system's commands meets its own words first."""
    shelved = Noun("shelf", "a shelf a system provides", takes=(Shelf,))
    shelved.verb("shelf show", calls=kept, acts=False)(_shelved)
    listed = nouns.commands(nouns=(shelved,), provides={Shelf: Shelf})
    assert [(name, entry.help) for name, entry in listed.items()][:2] == [
        ("shelf", shelved.about),
        ("run", nouns.run.about),
    ]
    found = nouns.verbs(nouns=(shelved,), provides={Shelf: Shelf})
    assert found[0].name == "shelf show"


def _reported(chosen: Writing) -> Report:
    """Report the note as text."""
    return Report(t"{chosen.text}")


def test_a_verb_that_writes_no_record_says_so_and_answers_in_text():
    told = Noun("told", "what a report tells")
    told.verb("told show", calls=kept, acts=False, writes=())(_reported)
    (verb,) = told.verbs({})
    assert verb.writes == ()
    said = verb.does(Writing(store="s.db", text="said"), Surface(str))
    assert isinstance(said, Report)
    assert isinstance(said.text, Template)
    assert str(markdown(said.text)) == "said"


def test_a_command_that_measures_nothing_reads_no_spans(tmp_path: Path, capsys):
    """The deployment's spans are read by a verb that measures a run, and by no other."""

    def unread() -> None:
        raise AssertionError("spans read")

    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    program = cli.group("effective", **nouns.commands(spans=unread))
    assert run_command(program, ["run", "list", "--store", store]) == 0


def test_a_writes_that_leaves_out_a_record_names_only_the_ones_left_out():
    with pytest.raises(WritesContradicted) as refused:
        notes.verb("note several", acts=False, writes=(Note,))(_several)
    assert refused.value.named == (Other,)
