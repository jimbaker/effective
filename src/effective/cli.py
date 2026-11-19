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

`--help` is the parser's: cyclopts writes it to stdout and the command returns `None`, as
`effective.command` allows for any parser put in front.
"""

import inspect
import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any

from pydantic import BaseModel, ValidationError

from effective.command import Refusal, Report, Said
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
from effective.markdown import table
from effective.ops import CompositionRefused

try:
    from cyclopts import App, Parameter
    from cyclopts.exceptions import CycloptsError
except ImportError as missing:
    raise ImportError("effective.cli needs the cli extra: effective[cli]") from missing

LAYER = "cli"
"""The layer the command line's flags compose as."""

_SHOW = "show"

_SCALARS: dict[str, Any] = {"bool": bool, "int": int, "float": float, "str": str}
_LISTS: dict[str, Any] = {
    "bool": list[bool],
    "int": list[int],
    "float": list[float],
    "str": list[str],
}


class FlagCollision(ValueError):
    """Two flags of one name: a declared name, an alias, `show`, or a positional name twice."""

    def __init__(self, flags: tuple[str, ...]) -> None:
        super().__init__(flags)
        self.flags = flags

    def __str__(self) -> str:
        return f"more than one flag is named {', '.join(self.flags)}"


def command[M: BaseModel](
    config: Config,
    model: type[M],
    run: Callable[[M], Said],
    *,
    name: str | None = None,
    positional: Sequence[str] = (),
    aliases: Mapping[str, Mapping[str, Value]] | None = None,
) -> Callable[[Sequence[str]], Said]:
    """A command for `effective.command.run`: its flags over `config`, resolved as `model`, then
    `run` on the result. `positional` names the declared names taken in order, and `aliases`
    maps a flag to the bindings it stands for."""
    return configured(
        config,
        model,
        lambda resolved, layered: run(resolved),
        name=name,
        positional=positional,
        aliases=aliases,
    )


def configured[M: BaseModel](
    config: Config,
    model: type[M],
    run: Callable[[M, Config], Said],
    *,
    name: str | None = None,
    positional: Sequence[str] = (),
    aliases: Mapping[str, Mapping[str, Value]] | None = None,
) -> Callable[[Sequence[str]], Said]:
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
    flags = {ident: ".".join(at) for ident, at in names.items()} | switches
    signature = inspect.Signature(
        [
            *(
                _flag(ident, config.schemas[at], inspect.Parameter.POSITIONAL_OR_KEYWORD)
                for ident, at in list(names.items())[: len(arguments)]
            ),
            *(
                _flag(ident, config.schemas[at], inspect.Parameter.KEYWORD_ONLY)
                for ident, at in list(names.items())[len(arguments) :]
            ),
            *(_switch(ident) for ident in switches),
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
            return Refusal(t"{refused}")
        return run(resolved, layered)

    entry.__signature__ = signature  # ty: ignore[unresolved-attribute]
    entry.__annotations__ = {p.name: p.annotation for p in signature.parameters.values()}
    app = App(
        name=name,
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
    public = [*(".".join(at) for at in config.names()), *aliases, _SHOW]
    # A bool flag also answers to its negation, `--no-critic`, which an alias may not take.
    negated = {".".join(at) for at in config.names() if _annotation(config.schemas[at]) is bool}
    public += [alias for alias in aliases if alias.removeprefix("no-") in negated]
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


def _flag(ident: str, schema: Schema, kind: Any) -> inspect.Parameter:
    return inspect.Parameter(ident, kind, default=None, annotation=_annotation(schema) | None)


def _switch(ident: str) -> inspect.Parameter:
    return inspect.Parameter(
        ident,
        inspect.Parameter.KEYWORD_ONLY,
        default=False,
        annotation=Annotated[bool, Parameter(negative="")],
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
