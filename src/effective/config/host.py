"""The host's half of `pin`: the `config.read` tool, answered from an environment the host hands
in, and a domain layer that installs it in a run's world. The workflow's half, and the rules a
variable reads by, are in `effective.config.pinned`."""

import json
from collections.abc import Generator, Mapping
from typing import Any, assert_never

from effective.config.combinator import (
    STR,
    Mistyped,
    Optional,
    Path,
    Schema,
    as_json,
    from_json,
    path,
    unspelled,
)
from effective.config.pinned import (
    READ,
    ConfigWire,
    Environ,
    Profile,
    ReadRefused,
    ReadRequest,
    UnknownProfile,
    Unparsed,
)
from effective.domain import CallTool, DomainOp
from effective.layers import DomainLayer, domain_layer


def read(request: ReadRequest, environ: Mapping[str, str]) -> ConfigWire:
    """The `config.read` tool: the bindings `request.source` holds in `environ`, or the refusal
    it met, recorded for `pin` to raise."""
    try:
        return _read(request, environ)
    except (Unparsed, UnknownProfile) as refused:
        return ConfigWire(refused=ReadRefused.of(refused))


def _read(request: ReadRequest, environ: Mapping[str, str]) -> ConfigWire:
    schemas = {path(name): unspelled(spelling) for name, spelling in request.schemas.items()}
    match request.source:
        case Environ() as source:
            bindings = {
                ".".join(at): as_json(_parsed(at, schema, source.variable(at), environ))
                for at, schema in sorted(schemas.items())
                if source.variable(at) in environ
            }
            return ConfigWire(bindings=bindings)
        case Profile(variable=variable, profiles=profiles):
            if (chosen := environ.get(variable)) is None:
                return ConfigWire()
            if chosen not in profiles:
                raise UnknownProfile(variable, tuple(sorted(profiles)))
            return ConfigWire(bindings=profiles[chosen], chosen=chosen)
        case unreachable:
            assert_never(unreachable)


def _parsed(at: Path, schema: Schema, variable: str, environ: Mapping[str, str]) -> Any:
    """A variable's text at `schema`: the text itself for a string, JSON for the rest. Any text
    that does not parse, an integer too long to convert among them, is `Unparsed`."""
    text = environ[variable]
    if schema == STR:
        return text
    if schema == Optional(STR):
        return None if text == "null" else text
    try:
        return from_json(at, schema, json.loads(text))
    except ValueError, Mistyped:
        raise Unparsed(at, schema, variable) from None


def reads(environ: Mapping[str, str]) -> DomainLayer[Any]:
    """A domain layer answering `config.read` from `environ`, passing every other op on: install
    it in the world of a run that pins, `compose_domain([reads(os.environ)], base)`."""

    @domain_layer
    def run(op: DomainOp[Any]) -> Generator[DomainOp[Any], Any, Any]:
        match op:
            case CallTool(name=name, args=args) if name == READ:
                return read(ReadRequest.model_validate(args), environ)
            case _:
                return (yield op)

    return run
