"""Effective's nouns and their verbs, and the one registry of verbs every surface mounts: the
command line (`commands`, and `effective` itself), HTTP and the operating pages
(`effective.operating_api`).

A noun collects verbs, each a function its decorator reads:

    run = Noun("run", "list runs, show one, and read its history")

    @run.verb("run list", calls=operating.runs, acts=False)
    def runs_listed(chosen: RunsListed, describe: Describe | None) -> list[RunRecord]:
        \"\"\"List runs, newest first.\"\"\"
        return operating.runs(
            chosen.store,
            queue=chosen.queue,
            state=chosen.state,
            workflow=chosen.workflow,
            config=chosen.config,
            describe=describe,
        )

| the verb's | is read from                                                                      |
| ---------- | --------------------------------------------------------------------------------- |
| name       | the decorator's literal, a noun and a verb as a person types them: `run list`     |
| options    | the first parameter's model: each field's type, default, and help (`cfg.of`)      |
| context    | the later parameters, by type: `Surface`, an optional `Describe`, `Registration`, |
|            | and the types the noun `takes=` from its system                                   |
| help       | the docstring, its first line listed as `about`: `list runs, newest first`        |
| `writes`   | the record kinds the return annotation names, when it names them all; otherwise   |
|            | `writes=`, which names each kind                                                  |
| answer     | a record, or a list or tuple of them, written in the format chosen; a `Records`   |
|            | in the format chosen unless it names one; a `Refusal`, a `Report`, an `int` (an   |
|            | exit code), or `None`, said as it is                                              |

A verb that takes the system's `Registration` is mounted only with a system's registration, and
left out of a mount without one. A noun whose `takes=` names a type its system does not provide
is refused when mounted (`Unprovided`). The decorator returns the function as written, so a test
calls it directly.
"""

import inspect
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import reduce
from operator import or_
from types import FunctionType, MappingProxyType, NoneType, UnionType
from typing import (
    Annotated,
    Any,
    NamedTuple,
    TypeAliasType,
    Union,
    assert_never,
    get_args,
    get_origin,
    get_type_hints,
)
from uuid import UUID

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_core import from_json

from effective import config as cfg
from effective import operating, storyread
from effective.cli import (
    COMMAND_NAME,
    CommandDeclaredTwice,
    Entry,
    NotACommandName,
    configurable,
    group,
    positional_names,
)
from effective.command import Records, Refusal, Report, Said
from effective.command import run as run_command
from effective.decision import UndecidedAnswer
from effective.engines.absurd_install import NoMigration, NotAsPinned, StepMissed
from effective.govern import NoGatePark
from effective.keys import Key, Segment
from effective.keys.registry import MapUnbuilt
from effective.operating import (
    Acting,
    Answer,
    ApprovalRecord,
    ApprovalsListed,
    BudgetRequest,
    CheckpointRecord,
    ComparedRecord,
    Deciding,
    DecisionRecord,
    Describe,
    DiagnosticRecord,
    Does,
    EdgeRecord,
    EventRecord,
    EventSent,
    Granting,
    GrantRecord,
    GraphRecord,
    GraphShown,
    LedgerRecord,
    LedgerShown,
    MixedWorkflows,
    NodeRecord,
    NoRunsOfConfig,
    NotABudgetRequest,
    NotGranted,
    NotRegistered,
    NotRequested,
    NotWaiting,
    OfAnotherQueue,
    OneRun,
    Options,
    OutsideView,
    PartlyDecided,
    PartlyStarted,
    PolicyRecord,
    PolicyRevisionRecord,
    PolicySet,
    PolicyShown,
    QueueOptions,
    QueueRecord,
    QueuesShown,
    Registration,
    ReservedParams,
    RevocationRecord,
    Revoking,
    RunRecord,
    RunRequestRecord,
    RunsCompared,
    RunsListed,
    RunsNotHeld,
    RunStarted,
    RunsWithoutConfig,
    StoreOptions,
    StoreRecord,
    Surface,
    TooFewGroups,
    Verb,
    View,
    WorkerRecord,
    WorkerStarted,
    WorkflowRecord,
    WorkflowShown,
    entries,
    on_queue,
    store_found,
    verb_words,
)
from effective.permission import Governance, Unregistered
from effective.postgres import UnreadableDsn
from effective.story_text import outline
from effective.storyread import (
    OUTCOMES,
    StoryRecord,
    StoryShown,
    StoryStepRecord,
    without_outcomes,
)
from effective.telemetry import SpanSource

CONTEXT: tuple[object, ...] = (Surface, Describe | None, Registration)
"""The types a verb's function may take after its options, each given by the mount or the
surface that offers the verb."""

TEXTS: tuple[type, ...] = (Refusal, Report, int, NoneType)
"""The answers that carry no record, each said as it is: an `int` is the command's exit code. A
verb declared `writes=()` returns these alone."""

ANSWERS: tuple[type, ...] = (*TEXTS, Records)
"""What a verb's function may return beside records it names: a `Records` carries records of
kinds its annotation does not name."""


class Undeclarable(TypeError):
    """A function a noun's decorator cannot read as the verb it names."""

    def __init__(self, verb: str, *found: object) -> None:
        super().__init__(verb, *found)
        self.verb = verb


class OfAnotherNoun(Undeclarable):
    """A verb declared on a noun its name does not begin with."""

    def __init__(self, verb: str, noun: str) -> None:
        super().__init__(verb, noun)
        self.noun = noun

    def __str__(self) -> str:
        return f"{self.verb} is declared on {self.noun}, a noun its name does not begin with"


class NotOptions(Undeclarable):
    """A verb's function whose first parameter is not annotated with a model of options."""

    def __str__(self) -> str:
        return f"{self.verb}'s function takes no model of options as its first parameter"


class UnknownContext(Undeclarable):
    """A verb's function takes a parameter of a type no mount provides, or of no type."""

    def __init__(self, verb: str, parameter: str) -> None:
        super().__init__(verb, parameter)
        self.parameter = parameter

    def __str__(self) -> str:
        return (
            f"{self.verb} takes {self.parameter}, of a type no mount provides; a verb takes its "
            f"options, then any of {', '.join(map(repr, CONTEXT))}, or of the types its noun "
            "takes from a system"
        )


class ContextReserved(ValueError):
    """A noun that takes, or a system that provides, context a mount gives itself (`CONTEXT`)."""

    def __init__(self, kind: object) -> None:
        super().__init__(kind)
        self.kind = kind

    def __str__(self) -> str:
        return f"{self.kind!r} is given by the mount, not by a system"


class Unprovided(ValueError):
    """A mount of a noun that does not provide a type the noun takes from its system."""

    def __init__(self, noun: str, kind: object) -> None:
        super().__init__(noun, kind)
        self.noun, self.kind = noun, kind

    def __str__(self) -> str:
        return f"the noun {self.noun} takes {self.kind!r}, which its system does not provide"


class Uncallable(Undeclarable):
    """A verb's function that cannot answer the call a mount makes: its options in order, then
    its context by name, returning its answer."""

    def __str__(self) -> str:
        return (
            f"{self.verb}'s function cannot be called as a verb is: f(options, **context), "
            f"returning its answer, not awaiting it"
        )


class Undocumented(Undeclarable):
    """A verb's function with no docstring to list it by."""

    def __str__(self) -> str:
        return f"{self.verb}'s function has no docstring, whose first line lists the verb"


class Undescribed(Undeclarable):
    """An option of a verb with no help to show."""

    def __init__(self, verb: str, field: str) -> None:
        super().__init__(verb, field)
        self.field = field

    def __str__(self) -> str:
        return f"{self.verb}'s option {self.field} has no description to show in its help"


class ActsUnsaid(Undeclarable):
    """A verb whose options are not `Acting` and whose declaration does not say whether it
    changes the store."""

    def __str__(self) -> str:
        return (
            f"{self.verb} does not say whether it changes the store: declare acts=True or "
            f"acts=False, which decides whether HTTP serves it by POST or GET"
        )


class ActsContradicted(Undeclarable):
    """A verb whose options are `Acting`, declared `acts=False`."""

    def __str__(self) -> str:
        return f"{self.verb} takes Acting options, so it acts: drop acts=False"


class ConfirmsReading(Undeclarable):
    """A verb that reads, declared `confirms=True`."""

    def __str__(self) -> str:
        return f"{self.verb} only reads, so a page has nothing to confirm: drop confirms=True"


class StreamUnselected(Undeclarable):
    """A verb that reads records from a stream, with no positional option to name it `-`."""

    def __str__(self) -> str:
        return f"{self.verb} accepts records, and no positional option names the stream with -"


class UnreadReturn(Undeclarable):
    """A verb's return annotation holds a shape the verb cannot write."""

    def __init__(self, verb: str, annotation: object) -> None:
        super().__init__(verb, annotation)
        self.annotation = annotation

    def __str__(self) -> str:
        return (
            f"{self.verb} returns {self.annotation!r}: a verb returns a record, a list or tuple "
            f"of them, or {', '.join(answer.__name__ for answer in ANSWERS)}"
        )


class UnreadWrites(Undeclarable):
    """A verb's return annotation names no record it writes, and `writes=` names none."""

    def __str__(self) -> str:
        return (
            f"{self.verb} returns no record its annotation names: say what it writes=..., or "
            "writes=() for a verb that answers in text alone"
        )


class WritesContradicted(Undeclarable):
    """A verb's `writes=` that leaves out records its return annotation names."""

    def __init__(self, verb: str, named: tuple[type[BaseModel], ...]) -> None:
        super().__init__(verb, named)
        self.named = named

    def __str__(self) -> str:
        return (
            f"{self.verb}'s writes= leaves out records its return annotation names: "
            f"{', '.join(record.__name__ for record in self.named)}"
        )


class KindUnnamed(Undeclarable):
    """A verb whose `writes=` holds `BaseModel`, which names no kind of record."""

    def __str__(self) -> str:
        return (
            f"{self.verb}'s writes= holds BaseModel, which names no kind of record: list the "
            "record types it writes, or writes=() for a verb that answers in text alone"
        )


class WritesOmitted(Undeclarable):
    """A verb whose return annotation can carry records of a kind it does not name (a `Records`,
    or `BaseModel` itself), and whose declaration names no kind of record for them: no `writes=`,
    or `writes=()`."""

    def __str__(self) -> str:
        return (
            f"{self.verb} can answer with records its annotation does not name: name each kind "
            "in writes=..., or annotate only text answers (TEXTS)"
        )


type Provided = Mapping[object, Callable[[], object]]
"""The context a mount provides, by type: each a function that gives it, called once for each call
of a verb that takes it, however many of the verb's parameters take it."""

type Mounted = Callable[[Provided], Verb[Any]]
"""A declared verb, mounted with the context a mount provides."""


_ROLES = TypeAdapter(tuple[str, ...])
"""The roles a declaration names, read strictly: one string names no roles, rather than a role
for each of its letters."""


class Declared(NamedTuple):
    """A verb as its noun holds it: the context a mount must provide for it, by type; how it
    mounts; and the roles its declaration grants it to."""

    needs: frozenset[object]
    mounted: Mounted
    roles: tuple[str, ...]


class Noun:
    """What a system offers of one thing, a noun on the command line (`run`), and its verbs
    (`run list`), each a function declared with `verb`. `about` says what the noun holds, as a
    command line's listing words it. `takes` names the types of the context a system provides
    its verbs, beside effective's (`CONTEXT`), such as the deployment its verbs act in."""

    def __init__(self, name: str, about: str, *, takes: tuple[type, ...] = ()) -> None:
        if not COMMAND_NAME.fullmatch(name):
            raise NotACommandName(name)
        if reserved := [kind for kind in takes if kind in CONTEXT]:
            raise ContextReserved(reserved[0])
        self.name, self.about, self.takes = name, about, takes
        self._declared: dict[str, Declared] = {}

    def verb[F: FunctionType](
        self,
        name: str,
        *,
        calls: FunctionType | None = None,
        accepts: type[BaseModel] | None = None,
        acts: bool | None = None,
        resumes: bool = True,
        confirms: bool = False,
        positional: Sequence[str] = (),
        writes: Sequence[type[BaseModel]] | None = None,
        roles: tuple[str, ...] = (),
    ) -> Callable[[F], F]:
        """Declare a function the verb `name`, the noun and a verb as a command line spells them
        (`run list`), so a search for the words a person types finds the declaration. `calls` is
        the function the verb renders, where it is not the declared function itself; `accepts`
        is the record an input named `-` reads from the surface's stream; `acts` says whether it
        changes the store, which decides how HTTP serves it: a verb whose options are `Acting`
        acts, and any other says `acts=True` or `acts=False`; `resumes=False` says an act leaves
        no run for a worker, so a server starts none after it; `confirms=True` has a page ask a
        person before it acts, where a deployment's `operating.confirm` does not name the act;
        `positional` names the options taken in order; `writes` names the records it writes where
        its return annotation does not, `()` for a verb whose annotation says it answers in text
        alone (`TEXTS`); and `roles` names the roles a deployment grants it to unless its own
        `operating.roles` says otherwise. The options' model chooses the guard (`guarded`).

        Raises an `Undeclarable` for a function the decorator cannot read as a verb."""

        def declared(function: F) -> F:
            noun, _ = verb_words(name)
            if noun != self.name:
                raise OfAnotherNoun(name, self.name)
            if name in self._declared:
                raise CommandDeclaredTwice(name)
            needs, mounted = _read(
                name,
                function,
                takes=self.takes,
                calls=calls or function,
                accepts=accepts,
                acts=acts,
                resumes=resumes,
                confirms=confirms,
                positional=tuple(positional),
                writes=writes,
            )
            named = _ROLES.validate_python(roles, strict=True)
            self._declared[name] = Declared(needs, mounted, tuple(dict.fromkeys(named)))
            return function

        return declared

    def verbs(self, provided: Provided) -> tuple[Verb[Any], ...]:
        """The noun's verbs whose context `provided` holds, by type, in the order declared.

        Raises `Unprovided` for a type the noun takes from its system that `provided` lacks."""
        if unprovided := [kind for kind in self.takes if kind not in provided]:
            raise Unprovided(self.name, unprovided[0])
        return tuple(
            held.mounted(provided)
            for held in self._declared.values()
            if held.needs <= provided.keys()
        )

    @property
    def roles(self) -> Mapping[str, tuple[str, ...]]:
        """The roles each verb's declaration grants it to by default, by the verb's name."""
        return MappingProxyType({name: held.roles for name, held in self._declared.items()})


def acting[M: Acting](verb: Does[M]) -> Does[M]:
    """The guard of a verb that changes a store for someone: `verb`, refused when no one is named
    to act, or when the store refuses the act, and guarded as `store_found` guards."""

    def checked(chosen: M, surface: Surface) -> Said:
        if not chosen.by:
            return Refusal("name who acts with --by")
        try:
            Segment(chosen.by)
        except ValueError as refused:
            return Refusal(t"--by names no one: {refused}")
        try:
            return verb(chosen, surface)
        except PartlyDecided as partly:
            return Records(partly.given, chosen.format, refused=Refusal(t"{partly}", code=1))
        except (NotWaiting, NotRequested, NotABudgetRequest, NotGranted, Unregistered) as refused:
            return Refusal(t"{refused}")
        except NoGatePark as refused:
            return Refusal(
                t"its run asked no approval at {str(refused)!r}, so none is there to revoke"
            )

    return store_found(checked)


def guarded(model: type[BaseModel]) -> Callable[[Does[Any]], Does[Any]]:
    """The guard of a verb whose options are `model`: `acting` for a change made as someone
    (`Acting`), `store_found` for a read or a change of a store (`StoreOptions`), and none for a
    verb that reads no store."""
    if issubclass(model, Acting):
        return acting
    if issubclass(model, StoreOptions):
        return store_found
    return lambda does: does


def _read(
    name: str,
    function: FunctionType,
    *,
    takes: tuple[type, ...],
    calls: FunctionType,
    accepts: type[BaseModel] | None,
    acts: bool | None,
    resumes: bool,
    confirms: bool,
    positional: tuple[str, ...],
    writes: Sequence[type[BaseModel]] | None,
) -> tuple[frozenset[object], Mounted]:
    """What a mount needs of `function`'s verb, and how it mounts it, read once."""
    model, context, hints = _signature(name, function, takes)
    acts_said = _acts(name, model, acts)
    if confirms and not acts_said:
        raise ConfirmsReading(name)
    if not (doc := inspect.getdoc(function)):
        raise Undocumented(name)
    if undescribed := [at for at, held in model.model_fields.items() if not held.description]:
        raise Undescribed(name, undescribed[0])
    config = cfg.of(model)
    positional_names(config, positional)
    if accepts is not None and not positional:
        raise StreamUnselected(name)
    if "return" not in hints:
        raise UnreadReturn(name, None)
    written = _written(name, _returned(name, hints["return"]), writes)
    surfaced = tuple(parameter for parameter, kind in context if kind is Surface)
    needed = {parameter: kind for parameter, kind in context if kind is not Surface}

    def mounted(provided: Provided) -> Verb[Any]:
        giving = {kind: provided[kind] for kind in needed.values()}

        def does(chosen: BaseModel, surface: Surface) -> Said:
            once = {kind: give() for kind, give in giving.items()}
            given = {parameter: once[kind] for parameter, kind in needed.items()}
            on = dict.fromkeys(surfaced, surface)
            return _said(function(chosen, **given, **on), chosen)

        return Verb(
            name,
            doc,
            config,
            model,
            calls,
            guarded(model)(does),
            written,
            reads=accepts,
            positional=positional,
            acts=acts_said,
            resumes=resumes,
            confirms=confirms,
        )

    return frozenset(needed.values()), mounted


def _written(
    name: str, returned: Returned, writes: Sequence[type[BaseModel]] | None
) -> tuple[type[BaseModel], ...]:
    """The records a verb writes: those its annotation names, or `writes=` where it names none
    or can carry records of a kind it does not name.

    Raises `KindUnnamed`, `WritesContradicted`, `UnreadWrites`, or `WritesOmitted` for a
    declaration that does not settle them."""
    records, unnamed = returned
    if BaseModel in (writes or ()):
        raise KindUnnamed(name)
    if writes is not None and (left_out := tuple(r for r in records if r not in writes)):
        raise WritesContradicted(name, left_out)
    if writes is None and not records:
        raise UnreadWrites(name)
    if unnamed and not writes:
        raise WritesOmitted(name)
    return tuple(writes) if writes is not None else records


def _acts(name: str, model: type[BaseModel], acts: bool | None) -> bool:
    """Whether a verb over `model`, declared `acts`, changes the store: it does when its options
    are `Acting`, and otherwise it says.

    Raises `ActsContradicted` or `ActsUnsaid` for a declaration that does not settle it."""
    if issubclass(model, Acting):
        if acts is False:
            raise ActsContradicted(name)
        return True
    if acts is None:
        raise ActsUnsaid(name)
    return acts


def _signature(
    name: str, function: FunctionType, takes: tuple[type, ...]
) -> tuple[type[BaseModel], tuple[tuple[str, object], ...], dict[str, Any]]:
    """The model of `function`'s options, the context each later parameter takes, and its type
    hints, once the call a mount makes, `function(options, **context)`, binds.

    Raises `NotOptions`, `UnknownContext`, or `Uncallable` for a function no mount can call."""
    parameters = list(inspect.signature(function).parameters.values())
    hints = get_type_hints(function)
    if not parameters or parameters[0].kind not in _IN_ORDER:
        raise NotOptions(name)
    options, *rest = parameters
    model = hints.get(options.name)
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise NotOptions(name)
    if any(parameter.kind not in _BY_NAME for parameter in rest) or _answers_later(function):
        raise Uncallable(name)
    context = tuple(
        (parameter.name, _context(name, parameter.name, hints, takes)) for parameter in rest
    )
    return model, context, hints


_IN_ORDER = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
"""How a verb's function takes its options: one argument, in order."""

_BY_NAME = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
"""How a verb's function takes each of its context: one argument, by name."""


def _answers_later(function: FunctionType) -> bool:
    """Whether calling `function` gives a coroutine or a generator in place of its answer."""
    return (
        inspect.iscoroutinefunction(function)
        or inspect.isgeneratorfunction(function)
        or inspect.isasyncgenfunction(function)
    )


def _context(
    name: str, parameter: str, hints: Mapping[str, Any], takes: tuple[type, ...]
) -> object:
    """The context type `parameter` takes, through a type alias of one: effective's, or one the
    noun `takes` from its system.

    Raises `UnknownContext` for a parameter of no type, or of a type no mount provides."""
    if (kind := _unaliased(hints.get(parameter), frozenset())) in (*CONTEXT, *takes):
        return kind
    raise UnknownContext(name, parameter)


_NAMED: tuple[object, ...] = (Surface, Describe, Registration)
"""The context types a mount provides by name, kept as named where an alias names them."""


def _unaliased(kind: Any, seen: frozenset[object]) -> Any:
    """`kind` with each alias it holds, at its top or in a union, replaced by what it names, down
    to the types `_NAMED` keeps; an alias that names itself, at any remove, is `_CYCLE`."""
    if kind in _NAMED:
        return kind
    if isinstance(kind, TypeAliasType):
        return _CYCLE if kind in seen else _unaliased(kind.__value__, seen | {kind})
    if get_origin(kind) in (Union, UnionType):
        members = [_unaliased(arg, seen) for arg in get_args(kind)]
        return _CYCLE if _CYCLE in members else reduce(or_, members)
    return kind


_CYCLE = object()
"""What `_unaliased` finds of an alias that names itself, which no mount provides."""


class Returned(NamedTuple):
    """What a return annotation says a verb answers with: the records it names, and whether a
    branch can carry records of a kind it does not name (`Records`, or `BaseModel` itself)."""

    records: tuple[type[BaseModel], ...]
    unnamed: bool


def _returned(name: str, annotation: Any, seen: frozenset[object] = frozenset()) -> Returned:
    """What a return annotation says: `list[RunRecord] | Refusal` names `(RunRecord,)`.

    Raises `UnreadReturn` for a branch that is not a record, a list or tuple of records, or one
    of `ANSWERS`, and for an alias that names itself."""
    if isinstance(annotation, TypeAliasType):
        if annotation in seen:
            raise UnreadReturn(name, annotation)
        return _returned(name, annotation.__value__, seen | {annotation})
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is Annotated:
        return _returned(name, args[0], seen)
    if origin in (Union, UnionType):
        return _joined([_returned(name, arg, seen) for arg in args])
    if annotation is None or annotation in TEXTS:
        return Returned((), unnamed=False)
    if annotation is Records:
        return Returned((), unnamed=True)
    if origin is list or origin is tuple:
        items = args[:1] if origin is tuple and args[1:] == (Ellipsis,) else args
    else:
        items = (annotation,)
    match [_modeled(item, seen) for item in items]:
        case found if found and None not in found:
            return _joined([held for held in found if held is not None])
        case _:
            raise UnreadReturn(name, annotation)


def _joined(each: Sequence[Returned]) -> Returned:
    """What several branches of an answer say together."""
    records = tuple(dict.fromkeys(record for one in each for record in one.records))
    return Returned(records, any(one.unnamed for one in each))


def _modeled(annotation: Any, seen: frozenset[object]) -> Returned | None:
    """The records an element of an answer names, through aliases and unions of them, and
    whether it holds `BaseModel` itself, which names no kind of record; `None` for an element
    that is not a record, or an alias that names itself."""
    if isinstance(annotation, TypeAliasType):
        if annotation in seen:
            return None
        return _modeled(annotation.__value__, seen | {annotation})
    if get_origin(annotation) in (Union, UnionType):
        held = [_modeled(arg, seen) for arg in get_args(annotation)]
        return None if None in held else _joined([one for one in held if one is not None])
    if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
        return None
    if annotation is BaseModel:
        return Returned((), unnamed=True)
    return Returned((annotation,), unnamed=False)


def _said(found: Said | list[BaseModel] | tuple[BaseModel, ...], chosen: BaseModel) -> Said:
    """What a verb's function returned, as its command says it: a record, or a list or tuple of
    them, in the format chosen; a `Records` in the format chosen unless it names one; and any
    other answer as it is."""
    chosen_format = getattr(chosen, "format", None)
    match found:
        case BaseModel():
            return Records(found, chosen_format)
        case list() | tuple():
            return Records(list(found), chosen_format)
        case Records(format=None):
            return replace(found, format=chosen_format)
        case _:
            return found


OPERATOR, APPROVER, AUDITOR, MANAGER = "operator", "approver", "auditor", "manager"
"""The roles a deployment starts with: who works runs, who decides approvals, who reads the
record, and who governs, each granted the verbs whose declarations name it."""

ADMIN = "admin"
"""The role a deployment starts with that holds every verb, whichever roles its declaration
names."""

READERS = (OPERATOR, APPROVER, AUDITOR, MANAGER)
"""The roles a declaration names to grant its verb to all of them, as `run list` does."""

OVERSEERS = (AUDITOR, MANAGER)
"""The roles that read a store's whole record: its ledger, policies, and budget."""

run = Noun("run", "list runs, show one, and read its history")


@run.verb("run list", calls=operating.runs, acts=False, roles=READERS)
def runs_listed(chosen: RunsListed, describe: Describe | None) -> list[RunRecord]:
    """List runs, newest first."""
    return operating.runs(
        chosen.store,
        queue=chosen.queue,
        state=chosen.state,
        workflow=chosen.workflow,
        config=chosen.config,
        describe=describe,
    )


@run.verb("run show", calls=operating.run, positional=("task",), acts=False, roles=READERS)
def run_shown(chosen: OneRun, describe: Describe | None) -> RunRecord | Refusal:
    """Show one run."""
    found = operating.run(chosen.store, UUID(chosen.task), queue=chosen.queue, describe=describe)
    return Refusal(t"the store holds no run {chosen.task}") if found is None else found


@run.verb(
    "run history", calls=operating.history, positional=("task",), acts=False, roles=OVERSEERS
)
def history_shown(chosen: OneRun) -> list[CheckpointRecord]:
    """A run's committed checkpoints, in order."""
    return operating.history(chosen.store, UUID(chosen.task), queue=chosen.queue)


@run.verb(
    "run story",
    calls=storyread.told,
    writes=(StoryRecord, StoryStepRecord),
    positional=("task",),
    acts=False,
    roles=READERS,
)
def run_told(
    chosen: StoryShown, surface: Surface, describe: Describe | None, register: Registration
) -> Records | Refusal:
    """Tell a run as a story: what each part of its work was for, and what came of it.

    The workflow's own steps say so (`effective.story`), and running it again over the run's
    record, which changes nothing, tells which of them the run took. What came of a step is told
    to a person who may approve a request or read a run's history; anyone else is told the steps
    and their reasons."""
    outcomes = any(surface.granted(verb) for verb in OUTCOMES)
    if not outcomes and chosen.view != "story":
        return Refusal(t"the {chosen.view} view tells what came of each step: ask for the story")
    found = storyread.told(
        chosen.store,
        register,
        UUID(chosen.task),
        queue=chosen.queue,
        view=chosen.view,
        describe=describe,
        spans=surface.measured_by(None),
    )
    if found is None:
        return Refusal(t"the store holds no run {chosen.task}")
    kept = found if outcomes else without_outcomes(found)
    return Records(kept, outline=outline(kept, chosen.view))


@run.verb(
    "run graph",
    calls=operating.run_graph,
    accepts=RunRecord,
    positional=("task",),
    acts=False,
    roles=(OPERATOR, *OVERSEERS),
)
def run_graphed(
    chosen: GraphShown, surface: Surface
) -> list[GraphRecord | NodeRecord | EdgeRecord | DiagnosticRecord] | Refusal:
    """A run's graph: its ops in commit order, measured by a span file.

    The graph is of one run, or of the runs a stream of run records names (`-`), drawn in a
    view, with the spans of a span file when one is named."""
    task_ids = [UUID(chosen.task)] if chosen.task != "-" else _streamed(chosen.queue, surface)
    if isinstance(task_ids, Refusal):
        return task_ids
    if (view := surface.views.get(chosen.view)) is None:
        named = ", ".join(surface.views)
        return Refusal(t"there is no view {chosen.view}: draw a run in {named}")
    try:
        return operating.run_graph(
            chosen.store,
            task_ids,
            queue=chosen.queue,
            view=view,
            spans=surface.measured_by(chosen.spans),
        )
    except (RunsNotHeld, MixedWorkflows, OutsideView, MapUnbuilt) as refused:
        return Refusal(t"{refused}")


@run.verb(
    "run compare",
    calls=operating.compare,
    accepts=RunRecord,
    positional=("runs",),
    acts=False,
    roles=OVERSEERS,
)
def runs_compared(
    chosen: RunsCompared, surface: Surface
) -> list[ComparedRecord | DiagnosticRecord] | Refusal:
    """One workflow's runs compared node by node across the configs they ran under.

    The runs are those on the queue of each config named, or those a stream of run records
    names (`-`), grouped by their configs. They are runs of one store, so runs that share its
    state (one ledger's books) are compared under that shared state."""
    task_ids = _streamed(chosen.queue, surface) if chosen.runs == "-" else None
    if isinstance(task_ids, Refusal):
        return task_ids
    try:
        return operating.compare(
            chosen.store,
            chosen.config,
            queue=chosen.queue,
            spans=surface.measured_by(chosen.spans),
            task_ids=task_ids,
        )
    except (
        TooFewGroups,
        RunsNotHeld,
        RunsWithoutConfig,
        NoRunsOfConfig,
        MixedWorkflows,
        MapUnbuilt,
    ) as refused:
        return Refusal(t"{refused}")


def _streamed(queue: str, surface: Surface) -> list[UUID] | Refusal:
    """The runs of the run records the surface's stream holds, each on `queue`."""
    listed = _queued(RunRecord, queue, surface)
    return listed if isinstance(listed, Refusal) else [one.task_id for one in listed]


def _queued[R: (RunRecord, ApprovalRecord, BudgetRequest)](
    model: type[R], queue: str, surface: Surface
) -> list[R] | Refusal:
    """The records of `model` the surface's stream holds, refused unless each is of `queue`."""
    match surface.records(model):
        case Refusal() as refused:
            return refused
        case list() as listed:
            try:
                return on_queue(listed, queue)
            except OfAnotherQueue as refused:
                return Refusal(t"{refused}")
        case unreachable:
            assert_never(unreachable)


@run.verb("run cancel", calls=operating.cancel, acts=True, positional=("task",), roles=(OPERATOR,))
def run_cancelled(chosen: OneRun) -> RunRecord | Refusal:
    """Cancel a run that has not finished."""
    found = operating.cancel(chosen.store, UUID(chosen.task), queue=chosen.queue)
    return Refusal(t"the store holds no run {chosen.task}") if found is None else found


@run.verb(
    "run start",
    calls=operating.start_runs,
    writes=(RunRecord,),
    accepts=RunRequestRecord,
    acts=True,
    positional=("workflow",),
    roles=(OPERATOR,),
)
def runs_started(
    chosen: RunStarted, surface: Surface, register: Registration
) -> list[RunRecord] | Records | Refusal:
    """Start a run of a workflow.

    The workflow is one the system registers; with `-`, a run starts for each run request read
    from standard input."""
    match _wanted(chosen, surface):
        case Refusal() as refused:
            return refused
        case list() as wanted:
            pass
        case unreachable:
            assert_never(unreachable)
    try:
        return operating.start_runs(chosen.store, register, wanted, queue=chosen.queue)
    except NotRegistered as unknown:
        return unknown.told_to(surface)
    except ReservedParams as refused:
        return Refusal(t"{refused}")
    except PartlyStarted as partly:
        return Records(partly.started, refused=Refusal(t"{partly}", code=1))


def _wanted(chosen: RunStarted, surface: Surface) -> list[RunRequestRecord] | Refusal:
    """The runs `chosen` requests: run requests read from the surface's stream (`-`), each with
    its key, or one run of its workflow with its params and key."""
    if chosen.workflow == "-":
        if chosen.params != "{}" or chosen.key:
            return Refusal("with -, each run request names its own params and key")
        match surface.records(RunRequestRecord):
            case Refusal() as refused:
                return refused
            case list() as wanted if any(one.key is None for one in wanted):
                return Refusal(
                    "a streamed run request names its key, so the stream can be sent again"
                )
            case list() as wanted:
                return wanted
            case unreachable:
                assert_never(unreachable)
    try:
        params = from_json(chosen.params)
    except ValueError as refused:
        return Refusal(t"--params is not JSON: {refused}")
    if not isinstance(params, dict):
        return Refusal("--params is a JSON object, of the run's params by name")
    return [RunRequestRecord(workflow=chosen.workflow, params=params, key=chosen.key or None)]


approval = Noun("approval", "the approval requests awaiting a decision")


@approval.verb(
    "approval list", calls=operating.approvals, acts=False, roles=(APPROVER, *OVERSEERS)
)
def approvals_listed(chosen: ApprovalsListed, describe: Describe | None) -> list[ApprovalRecord]:
    """List the runs waiting on a decision, with each request."""
    return operating.approvals(
        chosen.store, queue=chosen.queue, policy=chosen.policy, describe=describe
    )


@approval.verb(
    "approval approve",
    calls=operating.decide,
    accepts=ApprovalRecord,
    confirms=True,
    positional=("approvals",),
    roles=(APPROVER,),
)
def approved(chosen: Deciding, surface: Surface) -> list[DecisionRecord] | Refusal:
    """Approve the effect each request names.

    The requests are those read from standard input as records (`-`), or those of the one
    waiting run a task id or a run id names."""
    return _decided(chosen, surface, "approve")


@approval.verb(
    "approval reject",
    calls=operating.decide,
    accepts=ApprovalRecord,
    confirms=True,
    positional=("approvals",),
    roles=(APPROVER,),
)
def rejected(chosen: Deciding, surface: Surface) -> list[DecisionRecord] | Refusal:
    """Reject each request.

    The requests are those read from standard input as records (`-`), or those of the one
    waiting run a task id or a run id names."""
    return _decided(chosen, surface, "reject")


def _decided(
    chosen: Deciding, surface: Surface, decision: Answer
) -> list[DecisionRecord] | Refusal:
    asked = _selected(chosen, surface)
    if isinstance(asked, Refusal):
        return asked
    return operating.decide(
        chosen.store,
        asked,
        decision,
        by=chosen.by,
        queue=chosen.queue,
        policy=chosen.policy,
        reason=chosen.reason,
    )


@approval.verb(
    "approval revoke",
    calls=operating.revoke,
    accepts=ApprovalRecord,
    confirms=True,
    positional=("approvals",),
    roles=(MANAGER,),
)
def revoked(chosen: Revoking, surface: Surface) -> list[RevocationRecord] | Refusal:
    """Revoke an approval given, or still to be given.

    A name selects a run still waiting; to revoke an approval already given, pipe its saved
    approval record (`-`)."""
    asked = _selected(chosen, surface)
    if isinstance(asked, Refusal):
        return asked
    return operating.revoke(
        chosen.store, asked, by=chosen.by, reason=chosen.reason, queue=chosen.queue
    )


def _selected(chosen: Deciding | Revoking, surface: Surface) -> list[ApprovalRecord] | Refusal:
    """The approvals a decision names."""
    return _named(
        chosen.approvals,
        ApprovalRecord,
        lambda: operating.approvals(chosen.store, queue=chosen.queue),
        surface,
        chosen.queue,
    )


def _named[R: (ApprovalRecord, BudgetRequest)](
    named: str, model: type[R], held: Callable[[], Sequence[R]], surface: Surface, queue: str
) -> list[R] | Refusal:
    """The requests `named` names: records of `model` read from the stream (`-`), or the requests
    `held` finds of the one waiting run that `named` names, by its task id or by the system's key
    for it, its run id. A name that matches no waiting run, or more than one through either id, is
    refused: several runs of one key are decided only by piping the records meant."""
    if named == "-":
        match _queued(model, queue, surface):
            case Refusal() as refused:
                return refused
            case list() as found:
                pass
            case unreachable:
                assert_never(unreachable)
    else:
        try:
            task_id: UUID | None = UUID(named)
        except ValueError:
            task_id = None
        found = [
            request for request in held() if task_id == request.task_id or named == request.run_id
        ]
        if len(runs := {request.task_id for request in found}) > 1:
            return Refusal(
                t"{named} names {len(runs)} waiting runs; pipe the records of those meant (-)"
            )
    return found or Refusal(t"nothing named by {named} is waiting")


event = Noun("event", "the facts runs wait on")


@event.verb("event send", calls=operating.send, acts=True, positional=("name",), roles=(OPERATOR,))
def event_sent(chosen: EventSent) -> EventRecord | Refusal:
    """Deliver an event to every run that waits on its name.

    The runs are those on the queue named."""
    try:
        payload = from_json(chosen.payload)
        name = Key.parse(chosen.name)
    except ValueError as refused:
        return Refusal(t"{refused}")
    try:
        return operating.send(
            chosen.store, name.stored(), payload, queue=chosen.queue, run=chosen.run or None
        )
    except (operating.NotWaiting, operating.SeveralWaiting) as refused:
        return Refusal(t"{refused}")
    except UndecidedAnswer as refused:
        return Refusal(
            t"{refused}: decide an approval with approval approve or approval reject, and answer "
            t"a budget request with budget grant"
        )


ledger = Noun("ledger", "a run's canonical record")


@ledger.verb(
    "ledger show", calls=operating.ledger_rows, positional=("run",), acts=False, roles=OVERSEERS
)
def ledger_shown(chosen: LedgerShown) -> list[LedgerRecord]:
    """Show a run's ledger rows.

    They are its canonical rows, in the order they were appended."""
    return operating.ledger_rows(chosen.store, chosen.run, queue=chosen.queue, kind=chosen.kind)


policy = Noun("policy", "the policies that govern the runs the store admits to the queue")


@policy.verb("policy list", calls=operating.policies, acts=False, roles=OVERSEERS)
def policies_listed(chosen: QueueOptions) -> list[PolicyRecord]:
    """List the policies in force."""
    return operating.policies(chosen.store, queue=chosen.queue)


@policy.verb(
    "policy show", calls=operating.policies, positional=("name",), acts=False, roles=OVERSEERS
)
def policy_shown(chosen: PolicyShown) -> PolicyRecord | Refusal:
    """Show one policy in force."""
    held = operating.policies(chosen.store, queue=chosen.queue)
    match [one for one in held if one.name == chosen.name]:
        case [found]:
            return found
        case _:
            return Refusal(t"no policy {chosen.name} is in force")


@policy.verb("policy history", calls=operating.policy_history, acts=False, roles=OVERSEERS)
def policy_history(chosen: QueueOptions) -> list[PolicyRevisionRecord]:
    """Every revision of the policies, oldest first."""
    return operating.policy_history(chosen.store, queue=chosen.queue)


@policy.verb(
    "policy set",
    calls=operating.set_policy,
    accepts=Governance,
    positional=("file",),
    roles=(MANAGER,),
)
def policy_set(chosen: PolicySet, surface: Surface) -> PolicyRevisionRecord | Refusal:
    """Put a policy in force over the runs admitted from now on."""
    try:
        governance = Governance.model_validate_json(surface.text(chosen.file))
    except (OSError, ValidationError) as refused:
        return Refusal(t"{chosen.file} holds no governance: {refused}")
    return operating.set_policy(chosen.store, governance, by=chosen.by, queue=chosen.queue)


budget = Noun("budget", "the runs waiting on more budget")


@budget.verb("budget show", calls=operating.budget_requests, acts=False, roles=OVERSEERS)
def budget_shown(chosen: QueueOptions) -> list[BudgetRequest]:
    """List the runs waiting on a grant of budget."""
    return operating.budget_requests(chosen.store, queue=chosen.queue)


@budget.verb(
    "budget grant",
    calls=operating.grant,
    accepts=BudgetRequest,
    confirms=True,
    positional=("requests",),
    roles=(MANAGER,),
)
def granted(chosen: Granting, surface: Surface) -> list[GrantRecord] | Refusal:
    """Grant more budget to the runs that ask.

    The runs are those whose requests are read from standard input as records (`-`), or the
    one waiting run a task id or a run id names."""
    asked = _named(
        chosen.requests,
        BudgetRequest,
        lambda: operating.budget_requests(chosen.store, queue=chosen.queue),
        surface,
        chosen.queue,
    )
    if isinstance(asked, Refusal):
        return asked
    return operating.grant(chosen.store, asked, chosen.given, by=chosen.by, queue=chosen.queue)


queue = Noun("queue", "the store's queues, each with its runs counted")


@queue.verb("queue show", calls=operating.queues, acts=False, roles=(OPERATOR, *OVERSEERS))
def queues_shown(chosen: QueuesShown) -> list[QueueRecord]:
    """Count the runs in each state on each queue, or on the one named."""
    return operating.queues(chosen.store, queue=chosen.queue)


store = Noun("store", "set a store up for this release")


@store.verb("store init", calls=operating.store_init, acts=True)
def store_set_up(chosen: QueueOptions) -> list[StoreRecord] | Refusal:
    """Set a store up for this release, or bring one an earlier release wrote up to it."""
    try:
        return [operating.store_init(chosen.store, queue=chosen.queue)]
    except (UnreadableDsn, NotAsPinned, NoMigration, StepMissed) as refused:
        return Refusal(t"{refused}")


workflow = Noun("workflow", "the workflows the system registers")


@workflow.verb(
    "workflow list", calls=operating.workflows, acts=False, roles=(OPERATOR, *OVERSEERS)
)
def workflows_listed(chosen: Options, register: Registration) -> tuple[WorkflowRecord, ...]:
    """List the workflows."""
    return operating.workflows(register)


@workflow.verb(
    "workflow show",
    calls=operating.workflows,
    positional=("name",),
    acts=False,
    roles=(OPERATOR, *OVERSEERS),
)
def workflow_shown(
    chosen: WorkflowShown, surface: Surface, register: Registration
) -> list[WorkflowRecord] | Refusal:
    """Show one workflow."""
    registered = operating.workflows(register)
    if not (found := [one for one in registered if one.name == chosen.name]):
        return NotRegistered(chosen.name, [one.name for one in registered]).told_to(surface)
    return found


worker = Noun("worker", "claim and run the store's ready runs")


@worker.verb("worker start", calls=operating.work, acts=True, roles=(OPERATOR,))
def worker_started(
    chosen: WorkerStarted, surface: Surface, register: Registration
) -> list[WorkerRecord]:
    """Claim and run ready runs until stopped.

    Over HTTP, it resumes the host's worker, which works as the host started it, so a request
    names none of its options."""
    with surface.stopping() as stop:
        done = operating.work(
            chosen.store,
            register,
            queue=chosen.queue,
            until_empty=chosen.until_empty,
            stop=stop,
        )
    return [done]


NOUNS: tuple[Noun, ...] = (
    run,
    approval,
    event,
    ledger,
    policy,
    budget,
    queue,
    store,
    workflow,
    worker,
)
"""Effective's nouns, in the order a command line lists them."""


def default_roles(nouns: Sequence[Noun] = ()) -> dict[str, tuple[str, ...]]:
    """The roles a deployment starts with, each the verbs whose declarations grant it to the role,
    effective's and those of a system's `nouns`, in the order the nouns declare them: effective's
    roles first, then any other a declaration names, in the order named. `ADMIN` holds them all."""
    granted: dict[str, list[str]] = {role: [] for role in (*READERS, ADMIN)}
    for noun in (*NOUNS, *nouns):
        for name, roles in noun.roles.items():
            for role in dict.fromkeys((*roles, ADMIN)):
                granted.setdefault(role, []).append(name)
    return {role: tuple(names) for role, names in granted.items()}


def verbs(
    register: Registration | None = None,
    *,
    describe: Describe | None = None,
    nouns: Sequence[Noun] = (),
    provides: Provided = MappingProxyType({}),
) -> tuple[Verb[Any], ...]:
    """The operating verbs: those over a store, and with a system's `register` those that start its
    workflows and work its runs. With the system's `describe`, each approval says what it asks for,
    and each run what it is about, in the system's terms. The system's own `nouns` come first,
    so a person meets its words before effective's, their verbs given the context the system
    `provides`.

    Raises `CommandDeclaredTwice` for a name two declarations give, `Unprovided` for a type a
    noun takes that the system does not provide, and `ContextReserved` for one it provides that
    the mount gives."""
    if reserved := [kind for kind in provides if kind in CONTEXT]:
        raise ContextReserved(reserved[0])
    provided: dict[object, Callable[[], object]] = {Describe | None: lambda: describe, **provides}
    if register is not None:
        provided[Registration] = lambda: register
    found = tuple(verb for noun in (*nouns, *NOUNS) for verb in noun.verbs(provided))
    seen: set[str] = set()
    for verb in found:
        if verb.name in seen:
            raise CommandDeclaredTwice(verb.name)
        seen.add(verb.name)
    return found


def commands(
    register: Registration | None = None,
    *,
    describe: Describe | None = None,
    spans: Callable[[], SpanSource | None] = lambda: None,
    views: Mapping[str, View] = MappingProxyType({}),
    nouns: Sequence[Noun] = (),
    provides: Provided = MappingProxyType({}),
) -> dict[str, Entry]:
    """The operating commands, as a group's entries, for `effective` and for a system's command
    line to mount beside its own. Each names itself by its words alone (`run list`), which read the
    same under any program that mounts it. With a system's `register`, they also start its
    workflows and work its runs: `run start`, `workflow list`, `workflow show`, and `worker start`.
    With `describe`, each approval says what it asks for, and each run what it is about, in the
    system's terms. With `spans`, `run graph` and `run compare` measure a run by the deployment's
    spans when no span file is named. With `views`, `run graph --view NAME` draws a run in a view
    of the system's. The system's own `nouns` come first, their verbs given the context the
    system `provides`."""
    about = {noun.name: noun.about for noun in (*nouns, *NOUNS)}
    found = verbs(register, describe=describe, nouns=nouns, provides=provides)
    return entries(found, about, spans=spans, views=views)


def main(argv: Sequence[str] | None = None) -> int:
    """The `effective` command line."""
    program = configurable(group("effective", **commands()))
    return run_command(program, sys.argv[1:] if argv is None else argv)


__all__ = [
    "ANSWERS",
    "APPROVER",
    "AUDITOR",
    "CONTEXT",
    "MANAGER",
    "NOUNS",
    "OPERATOR",
    "OVERSEERS",
    "READERS",
    "TEXTS",
    "ActsContradicted",
    "ActsUnsaid",
    "ContextReserved",
    "KindUnnamed",
    "NotOptions",
    "Noun",
    "OfAnotherNoun",
    "StreamUnselected",
    "Uncallable",
    "Undeclarable",
    "Undescribed",
    "Undocumented",
    "UnknownContext",
    "Unprovided",
    "UnreadReturn",
    "UnreadWrites",
    "WritesContradicted",
    "WritesOmitted",
    "commands",
    "default_roles",
    "guarded",
    "history_shown",
    "main",
    "run",
    "run_cancelled",
    "run_graphed",
    "run_shown",
    "run_told",
    "runs_compared",
    "runs_listed",
    "runs_started",
    "verbs",
]
