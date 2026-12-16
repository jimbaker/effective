"""A command line a config stands up: each flag sets one declared name, as one more layer over the
config, and the command runs on the config resolved.

    firm = cfg.union(
        cfg.given("case", "sla-cap"),
        cfg.given("critic", True),
        cfg.given("erp", "scripted"),
    )
    main = command(firm, Firm, settle, positional=("case",), aliases={"odoo": {"erp": "odoo"}})
    run(main, sys.argv[1:])           # effective.command.run: writes what `settle` returns

- a positional argument, such as `discount`, sets the name `positional` lists in its place;
- `--critic` and `--no-critic` set a `bool` name;
- `--models.critic gpt` sets a leaf by its dotted name: a string takes the text, a number or a
  list of scalars its parse;
- an alias, such as `--odoo`, sets its bindings, here `erp="odoo"`;
- `config show` before the line, through `configurable`, prints each name's value and the layers
  that set it, as `history` holds them, then the config's digest, and runs nothing. A config
  keeps the layers that set a name, not the values they set, so the earlier values are not shown.
  `config check` composes the line's config and validates it against the command's model, or
  refuses as the command would; the checks a command makes as it runs are not made.

A record or a secret reference takes JSON. The flags compose as the layer `cli`, with `union` and
then `over`, so an alias and a flag that set one name to two values are a `Conflict`, and a value
the name's schema refuses is `Mistyped`. A refusal from composing, from resolving (the model's
own validation included) or from the parser is a `Refusal`, exit 2; `run` itself catches nothing.
Building the command refuses two flags of one name with `FlagCollision`, a mistake in the code
rather than on the command line.

A command line of several commands is a `group` of them, each an `Entry` of its help and the
command, and a group is a command, so groups nest:

    firm = group(
        "firm",
        case=Entry("settle a case", command(FIRM, Firm, settle, positional=("case",))),
        run=Entry("work with runs", group("firm run", list=Entry("list runs", listed))),
    )

A group hands the rest of the line to the command its first word names, returns its listing of
commands as a `Report` for no word or for `-h` or `--help`, and refuses a word it lacks. A command
name starts with a lower-case ASCII letter and holds lower-case letters, digits, and single
hyphens between its parts. Building a group refuses two names a typo apart, with
`CommandCollision`: one character added, dropped, or changed, two neighboring characters swapped,
or an `s` or `es` added, so `run` and `runs` cannot both be commands and a slip cannot reach the
other one.

A command built by `command` or `configured` leaves `--help` to the parser: cyclopts writes it to
stdout and the command returns `None`, as
`effective.command` allows for any parser put in front. Each flag's help is its field's
docstring in `model` (`use_attribute_docstrings`) and its value in `config`, and a field typed as a
`Literal` lists its choices. A flag is its name with `-` for `_`, so `until_settled` is
`--until-settled`, and a value the model refuses is refused as the flag that set it.
"""

import inspect
import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from functools import reduce
from itertools import combinations
from string.templatelib import Template
from types import MappingProxyType, NoneType, UnionType
from typing import (
    Annotated,
    Any,
    Literal,
    NamedTuple,
    TypeAliasType,
    Union,
    get_args,
    get_origin,
)
from weakref import WeakKeyDictionary

import cyclopts
from cyclopts import App, Parameter
from cyclopts.exceptions import CycloptsError
from pydantic import BaseModel, ValidationError
from pydantic.fields import FieldInfo
from pydantic_core import ErrorDetails

from effective.command import Command, Refusal, Report, Said
from effective.config.combinator import (
    Config,
    ListOf,
    Mistyped,
    Optional,
    Path,
    Scalar,
    Schema,
    UnboundName,
    Undeclared,
    Value,
    as_json,
    binding,
    declarations,
    digest,
    from_json,
    over,
    path,
    resolve,
    union,
)
from effective.markdown import markdown, plain, table
from effective.ops import CompositionRefused

LAYER = "cli"
"""The layer the command line's flags compose as."""

type Mode = Literal["run", "show", "check"]
"""What a configured command does with the line it resolves: run on it, show its config, or check
that it resolves."""

_MODE: ContextVar[Mode] = ContextVar("effective.cli.mode", default="run")

_SHOWS: WeakKeyDictionary[Command, tuple[str, ...] | None] = WeakKeyDictionary()
"""Each command that honors the mode: a group, with the words it names, or, with `None`, a command
`command` or `configured` built or one `shows_config` marks. `config show` and `config check`
refuse every other command before it runs."""

CONFIG_HELP = "print a command line's config, or check that it validates, and run nothing"

_SCALARS: dict[str, Any] = {"bool": bool, "int": int, "float": float, "str": str}
_LISTS: dict[str, Any] = {
    "bool": list[bool],
    "int": list[int],
    "float": list[float],
    "str": list[str],
}


class NotWhole(ValueError):
    """A whole-number flag given something else: a decimal, a hex literal, a word."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.text = text

    def __str__(self) -> str:
        return f"{self.text!r} is not a whole number"


def whole(type_: Any, tokens: Sequence[Any]) -> int | list[int]:
    """The whole numbers `tokens` spell in decimal, one for an `int` and each for a list, where
    the parser's own conversion would round `2.6` to 3 or read `0x2` as 2."""

    def read(text: str) -> int:
        if not _WHOLE.fullmatch(text):
            raise NotWhole(text)
        return int(text)

    numbers = [read(token.value) for token in tokens]
    return numbers if get_origin(type_) is list else numbers[0]


_WHOLE = re.compile(r"[+-]?\d+")
WHOLE = Parameter(converter=whole)
"""A parameter that reads a whole number, or a list of them, only as decimal digits: annotate an
`int` as `Annotated[int, WHOLE]`."""

STDIN = "-"
"""Standard input's name, by Unix convention: a value a command reads its records from."""

_STDIN_TOKEN = "\x00stdin"
"""`STDIN` as the parser is handed it, since cyclopts refuses a bare `-` as an unknown option: a
word no one types, which each parameter's converter turns back into `-` before converting. Every
other word reaches the parser as typed."""


def _from_stdin(convert: Callable[[Any, Sequence[Any]], Any] | None) -> Any:
    """A converter that reads `_STDIN_TOKEN` as `-`, then converts as `convert`, or as cyclopts
    does by default, so `-` meets a parameter's choices and fills a list as typed."""

    def converted(type_: Any, tokens: Sequence[Any]) -> Any:
        restored = [
            token.evolve(value=STDIN) if token.value == _STDIN_TOKEN else token for token in tokens
        ]
        return (
            convert(type_, restored) if convert is not None else cyclopts.convert(type_, restored)
        )

    return converted


class FlagCollision(ValueError):
    """Two flags of one name: a declared name, an alias, or a positional name twice."""

    def __init__(self, flags: tuple[str, ...]) -> None:
        super().__init__(flags)
        self.flags = flags

    def __str__(self) -> str:
        return f"more than one flag is named {', '.join(self.flags)}"


class Entry(NamedTuple):
    """A command a group names, with the help its group's listing gives it."""

    help: str
    command: Command


class NotACommandName(ValueError):
    """A group's command named other than by a lower-case word, such as `--help`: a name starts
    with a lower-case ASCII letter and holds lower-case letters, digits, and single hyphens."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"{self.name!r} is not a lower-case word, so it cannot name a command"


class CommandCollision(ValueError):
    """Two commands of one group a typo apart, so a slip of the keyboard would run the other."""

    def __init__(self, pairs: Sequence[tuple[str, str]]) -> None:
        super().__init__(pairs)
        self.pairs = tuple(pairs)

    def __str__(self) -> str:
        said = "; ".join(f"{a} and {b}" for a, b in self.pairs)
        return f"commands a typo apart, so a slip would run the other: {said}"


class CommandDeclaredTwice(ValueError):
    """One command name declared twice for one group, which can hold it once."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"command declared more than once: {self.name}"


def group(name: str, /, **entries: Entry) -> Command:
    """A command that hands the rest of its line to the command its first word names, lists its
    commands with no word or with `--help`, and refuses any other word. `name` is how its listing
    and its refusals name it."""
    if words := [word for word in entries if not COMMAND_NAME.fullmatch(word)]:
        raise NotACommandName(words[0])
    if pairs := [(a, b) for a, b in combinations(sorted(entries), 2) if _typo_apart(a, b)]:
        raise CommandCollision(pairs)

    def grouped(argv: Sequence[str]) -> Said:
        match argv:
            case [word, *_] if word in entries and not _honors_mode(entries[word].command):
                return Refusal(t"{name} {word} has no config to {_MODE.get()}")
            case [word, *rest] if word in entries:
                return entries[word].command(rest)
            case [] | ["-h" | "--help", *_]:
                rows = [[t"{word:code}", entry.help] for word, entry in entries.items()]
                return Report(t"{name}\n\n{table(['subcommand', 'what it does'], rows)}")
            case [word, *_]:
                return Refusal(t"{name} has no subcommand {word}: one of {', '.join(entries)}")

    _SHOWS[grouped] = tuple(entries)
    return grouped


COMMAND_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
"""A command's name: lower-case letters and digits, starting with a letter, with single hyphens
between them."""


def shows_config[C: Command](command: C) -> C:
    """`command`, marked as honoring `config show` and `config check`: it hands the line to a
    command that honors them too, as a wrapper does that builds its command from the line, and
    runs nothing itself."""
    _SHOWS.setdefault(command, None)
    return command


def _marked(command: Command) -> bool:
    """Whether `command` honors the mode; a command `_SHOWS` cannot hold, such as an unhashable
    callable, does not."""
    try:
        return command in _SHOWS
    except TypeError:
        return False


def _honors_mode(command: Command) -> bool:
    return _MODE.get() == "run" or _marked(command)


def configurable(root: Command) -> Command:
    """`root`, a program's whole command line, with `config show` and `config check` before any
    line it takes. `config show LINE` prints the config `LINE` composes to, each name's value and
    the layers that set it, then its digest. `config check LINE` composes it and validates it
    against the command's model, or refuses as the command would; the checks a command makes as
    it runs, such as whether a database is named, are not made. Neither runs the command: the
    mode passes through `root`'s groups to the command `command` or `configured` built at the
    line's end, and a command that does not honor it is refused before it runs.

    `root` is a group or a command `command` or `configured` built; a group that names `config`,
    or a word a typo away from it, is refused when the program is built."""
    if not _marked(root):
        raise ValueError(
            "configurable takes a group or a command that command or configured built"
        )
    words = _SHOWS[root]
    if pairs := [
        ("config", word) for word in words or () if word == "config" or _typo_apart("config", word)
    ]:
        raise CommandCollision(pairs)

    def inspecting(mode: Mode) -> Command:
        def said(argv: Sequence[str]) -> Said:
            token = _MODE.set(mode)
            try:
                return root(argv)
            finally:
                _MODE.reset(token)

        return said

    configs = group(
        "config",
        show=Entry(
            "print the config a command line composes to and the layers that set each name",
            inspecting("show"),
        ),
        check=Entry("compose a command line's config and validate it", inspecting("check")),
    )

    def said(argv: Sequence[str]) -> Said:
        match argv:
            case ["config", *rest]:
                return configs(rest)
            case ["-h" | "--help", *_] | [] if words is not None or argv:
                match listed := root(argv):
                    case Report(text=Template() as text, code=code):
                        return Report(t"{text}\n\n`config show|check LINE`: {CONFIG_HELP}", code)
                    case _:
                        return listed
            case _:
                return root(argv)

    return said


def _typo_apart(a: str, b: str) -> bool:
    """Whether one slip turns `a` into `b`: a character added, dropped, or changed, two neighboring
    characters swapped, or an `s` or `es` added."""
    short, long = sorted((a, b), key=len)
    if short in (long.removesuffix("s"), long.removesuffix("es")):
        return True
    if len(long) - len(short) == 1:
        return any(long[:at] + long[at + 1 :] == short for at in range(len(long)))
    if len(long) != len(short):
        return False
    differ = [at for at, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]
    match differ:
        case [_]:
            return True
        case [i, j] if j == i + 1:
            return a[i] == b[j] and a[j] == b[i]
        case _:
            return False


def command[M: BaseModel](
    config: Config,
    model: type[M],
    run: Callable[[M], Said],
    *,
    name: str | None = None,
    positional: Sequence[str] = (),
    aliases: Mapping[str, Mapping[str, Value]] | None = None,
    usage: str | None = None,
    help: str | None = None,
) -> Command:
    """A command for `effective.command.run`: its flags over `config`, resolved as `model`, then
    `run` on the result. `positional` names the declared names taken in order, `aliases` maps a
    flag to the bindings it stands for, and `usage`, when given, is the line `--help` opens with
    in place of the one the parser writes. `help` is what `--help` says the command does; the
    model's docstring says it where none is given."""
    return configured(
        config,
        model,
        lambda resolved, layered: run(resolved),
        name=name,
        positional=positional,
        aliases=aliases,
        usage=usage,
        help=help,
    )


def configured[M: BaseModel](
    config: Config,
    model: type[M],
    run: Callable[[M, Config], Said],
    *,
    name: str | None = None,
    positional: Sequence[str] = (),
    aliases: Mapping[str, Mapping[str, Value]] | None = None,
    usage: str | None = None,
    help: str | None = None,
) -> Command:
    """`command`, with `run` given the layered config beside the model it resolves to, for a run
    that admits the config's digest or prints its provenance."""
    aliases = dict(aliases or {})
    arguments = positional_names(config, positional, aliases)
    options = [at for at in config.names() if at not in arguments]
    # Each parameter's Python name is generated, and the flag takes its name from `flags`, so a
    # declared name, a keyword or a hyphenated alias each reach the parser as written.
    idents = [f"p{index}" for index in range(len(config.names()) + len(aliases))]
    names = dict(zip(idents, [*arguments, *options], strict=False))
    switches = dict(zip(idents[len(names) :], sorted(aliases), strict=True))
    flags = {ident: _flag_name(at) for ident, at in names.items()} | switches
    kinds: list[Any] = [inspect.Parameter.POSITIONAL_OR_KEYWORD] * len(arguments)
    kinds += [inspect.Parameter.KEYWORD_ONLY] * len(options)
    signature = inspect.Signature(
        [
            *(
                _flag(ident, config, model, at, kind)
                for (ident, at), kind in zip(names.items(), kinds, strict=True)
            ),
            *(_switch(ident, switches[ident], aliases) for ident in switches),
        ]
    )

    def entry(*args: Any, **chosen: Any) -> Said:
        chosen |= dict(zip(idents, args, strict=False))
        values = {names[ident]: value for ident, value in chosen.items() if ident in names}
        on = {switches[ident] for ident, value in chosen.items() if ident in switches and value}
        try:
            layered = over(config, union(*_parts(config, values, on, aliases)), layer=LAYER)
            if (mode := _MODE.get()) == "show":
                return Report(_shown(layered))
            resolved = resolve(layered, model)
        except UnboundName as unbound:
            return Refusal(_unbound(unbound, model))
        except CompositionRefused as refused:
            return Refusal(t"{refused}")
        except ValidationError as refused:
            return Refusal(options_refused(refused.errors()))
        if mode == "check":
            return Report(t"the config validates, digest {digest(layered):code}")
        return run(resolved, layered)

    entry.__signature__ = signature  # ty: ignore[unresolved-attribute]
    entry.__annotations__ = {p.name: p.annotation for p in signature.parameters.values()}
    app = App(
        name=name,
        help=inspect.cleandoc(model.__dict__.get("__doc__") or "") if help is None else help,
        help_format="markdown",
        usage=usage,
        version_flags=[],
        result_action="return_value",
        exit_on_error=False,
        print_error=False,
        default_parameter=Parameter(name_transform=lambda ident: flags.get(ident, ident)),
    )
    app.default(entry)

    def said(argv: Sequence[str]) -> Said:
        try:
            return app([_STDIN_TOKEN if word == STDIN else word for word in argv])
        except CycloptsError as refused:
            return Refusal(t"{refused}")

    return shows_config(said)


def positional_names(
    config: Config, positional: Sequence[str], aliases: Mapping[str, Any] = MappingProxyType({})
) -> list[Path]:
    """The names `positional` takes in order, as paths, for a command over `config` with the
    flags `aliases` adds: each declared once, and no flag named twice.

    Raises `Undeclared` for a positional name `config` does not declare, and `FlagCollision` for
    a flag or a positional name given twice."""
    arguments = [path(dotted) for dotted in positional]
    declared = declarations(config)
    if undeclared := [at for at in arguments if at not in declared]:
        raise Undeclared(undeclared, LAYER)
    # Names compare as their flags spell them, `_` as `-`, since the parser reads them so.
    flagged = {alias: alias.replace("_", "-") for alias in aliases}
    public = [*(_flag_name(at) for at in config.names()), *flagged.values()]
    # A bool flag also answers to its negation, `--no-critic`, which an alias may not take.
    negated = {_flag_name(at) for at in declared if _annotation(declared[at]) is bool}
    public += [flag for flag in flagged.values() if flag.removeprefix("no-") in negated]
    for names in (public, positional):
        if clashes := sorted(flag for flag, n in Counter(names).items() if n > 1):
            raise FlagCollision(tuple(clashes))
    return arguments


def _parts(
    config: Config,
    values: Mapping[Path, Any],
    on: set[str],
    aliases: Mapping[str, Mapping[str, Value]],
) -> list[Config]:
    """The bindings the command line chose: each flag at its name's schema, and each alias on."""
    declared = declarations(config)
    parts = [_bound(config, at, _read(at, declared[at], raw)) for at, raw in values.items()]
    for alias in sorted(on & set(aliases)):
        parts.extend(_bound(config, path(name), value) for name, value in aliases[alias].items())
    return parts


def _bound(config: Config, at: Path, value: Value) -> Config:
    """`value` bound at the base's schema, or as it reads when the base lacks the name, for `over`
    to refuse."""
    return binding(config, ".".join(at), value)


def _annotation(schema: Schema) -> Any:
    """What the parser converts a flag to: a scalar, a list of scalars, and text for JSON."""
    match schema:
        case Scalar(kind=kind):
            return _SCALARS[kind]
        case Optional(inner=inner):
            return _annotation(inner)
        case ListOf(item=Scalar(kind=kind)):
            return _LISTS[kind]
        case _:
            return str


def _read(at: Path, schema: Schema, raw: Any) -> Value:
    """A parsed flag as a value at `schema`: JSON for a schema the parser has no type for."""
    return from_json(at, schema, decoded(at, schema, raw) if _annotation(schema) is str else raw)


def decoded(at: Path, schema: Schema, raw: str) -> Any:
    """An option given as text, as JSON reads it: the text itself where `schema` is text, else
    its JSON, as a flag the parser has no type for and a request's query option are read."""
    if schema in (Scalar("str"), Optional(Scalar("str"))):
        return raw
    try:
        return json.loads(raw)
    except ValueError:  # not JSON, or a number longer than the interpreter converts
        raise Mistyped(at, schema, raw) from None


def _option_name(at: Path) -> str:
    return ".".join(at)


def _flag_name(at: Path) -> str:
    return _option_name(at).replace("_", "-")


def _flag(
    ident: str, config: Config, model: type[BaseModel], at: Path, kind: Any
) -> inspect.Parameter:
    """The parameter for the name `at`: its choices when its field is a `Literal`, and its help,
    the field's description and the value `config` gives it."""
    field = _field(model, at)
    choices = _choices(field.annotation) if field is not None else None
    schema = declarations(config)[at]
    annotation = choices or _annotation(schema)
    described = _described(model, at)
    if at in config.families:
        members = {
            held[-1]: as_json(value) for held, value in config.values.items() if held[:-1] == at
        }
        shown = markdown(t"{described} Default: {json.dumps(members):code}.")
    elif at in config.values:
        shown = markdown(t"{described} Default: {json.dumps(as_json(config.values[at])):code}.")
    else:
        shown = markdown(t"{described} Required.")
    counted = _annotation(schema) in (int, list[int])
    parameter = Parameter(help=str(shown), converter=_from_stdin(whole if counted else None))
    return inspect.Parameter(
        ident, kind, default=None, annotation=Annotated[annotation | None, parameter]
    )


def _described(model: type[BaseModel], at: Path) -> str:
    """The help `model` gives the name `at`: its field's description, or nothing."""
    field = _field(model, at)
    return field.description if field is not None and field.description else ""


def _field(model: type[BaseModel], at: Path) -> FieldInfo | None:
    """The field `model` declares at the dotted name `at`, through nested models, or `None`."""
    field = model.model_fields.get(at[0])
    match at[1:]:
        case () | None:
            return field
        case rest if field is not None and isinstance(field.annotation, type):
            nested = field.annotation
            return _field(nested, rest) if issubclass(nested, BaseModel) else None
        case _:
            return None


def _choices(annotation: Any) -> Any:
    """The `Literal` an annotation is: itself, through a `type` alias, or beside `None`; `None` for
    any other annotation, a `Literal` among other types or in a list included."""
    if isinstance(annotation, TypeAliasType):
        return _choices(annotation.__value__)
    if get_origin(annotation) is Literal:
        return annotation
    if get_origin(annotation) in (Union, UnionType):
        match [arg for arg in get_args(annotation) if arg is not NoneType]:
            case [only] if len(get_args(annotation)) == 2:
                return _choices(only)
    return None


def _unbound(unbound: UnboundName, model: type[BaseModel]) -> Template:
    """A line for each flag the command line must set and left unset, with the flag's help."""
    lines = [
        t"set --{_flag_name(at)}: {described}"
        if (described := _described(model, at))
        else t"set --{_flag_name(at)}"
        for at in unbound.names
    ]
    return _paragraphs(lines)


OWN_REASONS = frozenset({"value_error", "assertion_error"})
"""The kinds of a model's refusal whose reason a validator wrote, from an exception that may
quote the value it was given; a validator that means its reason to be shown raises a
`PydanticCustomError`, whose kind is its own."""


def options_refused(refused: Sequence[ErrorDetails], *, served: bool = False) -> Template:
    """The model's refusal (its errors), a line for each value it refused, naming the option that
    set it: a flag on the command line, or, `served`, the option's name in a request, a list's
    item by its place (`subjects.1`). It shows none of the values the model was given, which may
    hold a secret, such as a store's password; served, a validator's own reason (`OWN_REASONS`)
    is said as a refusal alone, since a server's options include the values it sets."""
    lines = [
        t"{_option(error['loc'], served)}: {_reason(error, served)}"
        if error["loc"]
        else t"{_reason(error, served)}"
        for error in refused
    ]
    return _paragraphs(lines)


def _option(loc: tuple[int | str, ...], served: bool) -> str:
    at = tuple(str(part) for part in loc)
    return _option_name(at) if served else plain(t"--{_flag_name(at)}")


def _reason(error: ErrorDetails, served: bool) -> str:
    return "this value is refused" if served and error["type"] in OWN_REASONS else error["msg"]


def _paragraphs(lines: list[Template]) -> Template:
    """`lines` as a refusal's paragraphs, one each: a terminal joins lines one newline apart."""
    return reduce(lambda said, line: t"{said}\n\n{line}", lines[1:], lines[0])


def _switch(
    ident: str, name: str, aliases: Mapping[str, Mapping[str, Value]]
) -> inspect.Parameter:
    """An alias, whose help is the bindings it stands for."""
    described = str(
        markdown(t"Set {json.dumps({k: as_json(v) for k, v in aliases[name].items()}):code}.")
    )
    return inspect.Parameter(
        ident,
        inspect.Parameter.KEYWORD_ONLY,
        default=False,
        annotation=Annotated[bool, Parameter(negative="", show_default=False, help=described)],
    )


def _shown(config: Config) -> Any:
    """The provenance table `config show` prints: each name, its value, and the layers that set it,
    as `history` holds them, `base` for none; a family, with the members its rows below show,
    or `{}` when it has none, since that is what it resolves to; then the digest."""
    rows = []
    for at in config.names():
        layers = config.histories.get(at, ())
        named = [layer or '""' for layer in layers] or ["base"]
        if at in config.families:
            keys = sorted(member[-1] for member in config.values if member[:-1] == at)
            shown = t"family of {', '.join(keys)}" if keys else t"{'{}':code}"
            rows.append([t"{'.'.join(at):code}", shown, "family"])
            continue
        value = json.dumps(as_json(config.values[at])) if at in config.values else "unbound"
        rows.append([t"{'.'.join(at):code}", t"{value:code}", ", ".join(named)])
    head = ["name", "value", "layers"]
    return t"{table(head, rows)}\n\ndigest {digest(config):code}"
