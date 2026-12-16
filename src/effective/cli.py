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
- `--show` prints each name's value and the layers that set it, as `history` holds them, then
  the config's digest, and runs nothing. A config keeps the layers that set a name, not the
  values they set, so the earlier values are not shown.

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
from functools import reduce
from itertools import combinations
from string.templatelib import Template
from types import NoneType, UnionType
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

from cyclopts import App, Parameter
from cyclopts.exceptions import CycloptsError
from pydantic import BaseModel, ValidationError
from pydantic.fields import FieldInfo

from effective.command import Command, Refusal, Report, Said
from effective.config.combinator import (
    Config,
    ListOf,
    Mistyped,
    Optional,
    Path,
    Scalar,
    Schema,
    Undeclared,
    Value,
    as_json,
    digest,
    from_json,
    given,
    over,
    path,
    resolve,
    union,
)
from effective.markdown import markdown, table
from effective.ops import CompositionRefused

LAYER = "cli"
"""The layer the command line's flags compose as."""

_SHOW = "show"
SHOW_HELP = "Print each setting, its value and the layers that set it, then run nothing."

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


class FlagCollision(ValueError):
    """Two flags of one name: a declared name, an alias, `show`, or a positional name twice."""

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


def group(name: str, /, **entries: Entry) -> Command:
    """A command that hands the rest of its line to the command its first word names, lists its
    commands with no word or with `--help`, and refuses any other word. `name` is how its listing
    and its refusals name it."""
    if words := [word for word in entries if not _COMMAND_NAME.fullmatch(word)]:
        raise NotACommandName(words[0])
    if pairs := [(a, b) for a, b in combinations(sorted(entries), 2) if _typo_apart(a, b)]:
        raise CommandCollision(pairs)

    def grouped(argv: Sequence[str]) -> Said:
        match argv:
            case [word, *rest] if word in entries:
                return entries[word].command(rest)
            case [] | ["-h" | "--help", *_]:
                rows = [[t"{word:code}", entry.help] for word, entry in entries.items()]
                return Report(t"{name}\n\n{table(['command', 'help'], rows)}")
            case [word, *_]:
                return Refusal(t"{name} has no command {word}: one of {', '.join(entries)}")

    return grouped


_COMMAND_NAME = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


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
) -> Command:
    """A command for `effective.command.run`: its flags over `config`, resolved as `model`, then
    `run` on the result. `positional` names the declared names taken in order, `aliases` maps a
    flag to the bindings it stands for, and `usage`, when given, is the line `--help` opens with
    in place of the one the parser writes."""
    return configured(
        config,
        model,
        lambda resolved, layered: run(resolved),
        name=name,
        positional=positional,
        aliases=aliases,
        usage=usage,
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
) -> Command:
    """`command`, with `run` given the layered config beside the model it resolves to, for a run
    that admits the config's digest or prints its provenance."""
    aliases = dict(aliases or {})
    arguments = _checked(config, positional, aliases)
    options = [at for at in config.names() if at not in arguments]
    # Each parameter's Python name is generated, and the flag takes its name from `flags`, so a
    # declared name, a keyword or a hyphenated alias each reach the parser as written.
    idents = [f"p{index}" for index in range(len(config.names()) + len(aliases) + 1)]
    names = dict(zip(idents, [*arguments, *options], strict=False))
    switches = dict(zip(idents[len(names) :], [*sorted(aliases), _SHOW], strict=True))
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
            if _SHOW in on:
                return Report(_shown(layered))
            resolved = resolve(layered, model)
        except CompositionRefused as refused:
            return Refusal(t"{refused}")
        except ValidationError as refused:
            return Refusal(_refused(refused))
        return run(resolved, layered)

    entry.__signature__ = signature  # ty: ignore[unresolved-attribute]
    entry.__annotations__ = {p.name: p.annotation for p in signature.parameters.values()}
    app = App(
        name=name,
        help=inspect.cleandoc(model.__dict__.get("__doc__") or ""),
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
            return app(list(argv))
        except CycloptsError as refused:
            return Refusal(t"{refused}")

    return said


def _checked(config: Config, positional: Sequence[str], aliases: Mapping[str, Any]) -> list[Path]:
    """The positional names as paths, each declared once, and no flag named twice."""
    arguments = [path(dotted) for dotted in positional]
    if undeclared := [at for at in arguments if at not in config.schemas]:
        raise Undeclared(undeclared, LAYER)
    # Names compare as their flags spell them, `_` as `-`, since the parser reads them so.
    flagged = {alias: alias.replace("_", "-") for alias in aliases}
    public = [*(_flag_name(at) for at in config.names()), *flagged.values(), _SHOW]
    # A bool flag also answers to its negation, `--no-critic`, which an alias may not take.
    negated = {_flag_name(at) for at in config.names() if _annotation(config.schemas[at]) is bool}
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
    parts = [_bound(config, at, _read(at, config.schemas[at], raw)) for at, raw in values.items()]
    for alias in sorted(on & set(aliases)):
        parts.extend(_bound(config, path(name), value) for name, value in aliases[alias].items())
    return parts


def _bound(config: Config, at: Path, value: Value) -> Config:
    """`value` bound at the base's schema, or as it reads when the base lacks the name, for `over`
    to refuse."""
    dotted = ".".join(at)
    return (
        given(dotted, value, config.schemas[at]) if at in config.schemas else given(dotted, value)
    )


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
    if (
        _annotation(schema) is str
        and schema != Scalar("str")
        and schema != Optional(Scalar("str"))
    ):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise Mistyped(at, schema, raw) from None
    return from_json(at, schema, raw)


def _flag_name(at: Path) -> str:
    return ".".join(at).replace("_", "-")


def _flag(
    ident: str, config: Config, model: type[BaseModel], at: Path, kind: Any
) -> inspect.Parameter:
    """The parameter for the name `at`: its choices when its field is a `Literal`, and its help,
    the field's description and the value `config` gives it."""
    field = _field(model, at)
    choices = _choices(field.annotation) if field is not None else None
    annotation = choices or _annotation(config.schemas[at])
    described = field.description if field is not None and field.description else ""
    shown = (
        markdown(t"{described} Default: {json.dumps(as_json(config.values[at])):code}.")
        if at in config.values
        else markdown(t"{described}")
    )
    counted = _annotation(config.schemas[at]) in (int, list[int])
    parameter = Parameter(help=str(shown), converter=whole if counted else None)
    return inspect.Parameter(
        ident, kind, default=None, annotation=Annotated[annotation | None, parameter]
    )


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


def _refused(refused: ValidationError) -> Template:
    """The model's refusal, a line for each value it refused, naming the flag that set it."""
    lines = [
        t"--{_flag_name(tuple(str(part) for part in error['loc']))}: {error['msg']}"
        if error["loc"]
        else t"{error['msg']}"
        for error in refused.errors()
    ]
    return reduce(lambda said, line: t"{said}\n{line}", lines[1:], lines[0])


def _switch(
    ident: str, name: str, aliases: Mapping[str, Mapping[str, Value]]
) -> inspect.Parameter:
    """`--show`, or an alias, whose help is the bindings it stands for."""
    described = (
        SHOW_HELP
        if name == _SHOW
        else str(
            markdown(t"Set {json.dumps({k: as_json(v) for k, v in aliases[name].items()}):code}.")
        )
    )
    return inspect.Parameter(
        ident,
        inspect.Parameter.KEYWORD_ONLY,
        default=False,
        annotation=Annotated[bool, Parameter(negative="", show_default=False, help=described)],
    )


def _shown(config: Config) -> Any:
    """The provenance table `--show` prints: each name, its value and the layers that set it, as
    `history` holds them, `base` for none; then the digest."""
    rows = []
    for at in config.names():
        layers = config.histories.get(at, ())
        value = json.dumps(as_json(config.values[at])) if at in config.values else "unbound"
        named = [layer or '""' for layer in layers] or ["base"]
        rows.append([t"{'.'.join(at):code}", t"{value:code}", ", ".join(named)])
    head = ["name", "value", "layers"]
    return t"{table(head, rows)}\n\ndigest {digest(config):code}"
