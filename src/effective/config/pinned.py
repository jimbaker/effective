"""Host values read and recorded: the environment, and a deployment profile it selects.

    firm = cfg.union(cfg.given("erp", "scripted"), cfg.given("critic", True))
    live = yield from pin("firm.env", Environ(prefix="FIRM"), firm, layer="env")

`pin` is a checkpointed `config.read` tool call, so every replay serves the first checkpointed
outcome, the bindings or the refusal, and never reads the host. A run that stops between the read
and its checkpoint reads again when it resumes. The read is named by its subject before it happens
(`config:firm.env`), so two reads in one task are told apart, and its key does not depend on what
the read returns. The host's world answers the call: `effective.config.host.reads(environ)` is a
domain layer that does.

- `Environ(prefix="FIRM")` reads `FIRM_` plus each declared name's segments, upper-cased and
  joined by `__` (`models.critic` is `FIRM_MODELS__CRITIC`), and records the bindings it found.
- `Profile(profiles=...)` reads the variable `EFFECTIVE_PROFILE`, which names one of `profiles`,
  and records the name chosen and that profile's bindings, so a replay uses what the profile held
  then.

A variable reads as text at a `str` schema (and `optional(str)`, where `null` is `None`), and as
JSON at every other: `FIRM_CRITIC=false`, `FIRM_BUDGET=5.0`, `FIRM_SEEDS=[1,2]`. A variable that
is absent leaves its name to the base; one its schema refuses is `Unparsed`, which names the
variable and never its value, since the value may be a credential set by mistake. The tool
records the refusal, and `pin` raises it, live and on replay.

Composing in code (`union`, `over`) records nothing: it is deterministic, and a replay reruns it.
"""

import re
from typing import Any, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field, field_validator

from effective.api import Effect, step
from effective.config.combinator import (
    Config,
    Path,
    Schema,
    UnboundName,
    Undeclared,
    as_json,
    from_json,
    given,
    over,
    path,
    spelled,
    union,
    unspelled,
)
from effective.domain import CallTool
from effective.keys import Name, compose_key
from effective.ops import CompositionRefused

READ = "config.read"
"""The tool a host's world supplies to answer `pin`."""

_PREFIX = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*")


class NotAPrefix(ValueError):
    """An environment prefix that is not upper-case words joined by one underscore."""

    def __init__(self, prefix: str) -> None:
        super().__init__(prefix)
        self.prefix = prefix

    def __str__(self) -> str:
        return f"a prefix is upper-case words joined by one underscore, not {self.prefix!r}"


class Environ(BaseModel):
    """The process environment, each declared name under `prefix`."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["environ"] = "environ"
    prefix: str

    @field_validator("prefix")
    @classmethod
    def _upper(cls, prefix: str) -> str:
        if not _PREFIX.fullmatch(prefix):
            raise NotAPrefix(prefix)
        return prefix

    def variable(self, at: Path) -> str:
        """The variable that sets `at`: one name to one variable, since no segment holds `__`."""
        return "_".join((self.prefix, "__".join(segment.upper() for segment in at)))


class Profile(BaseModel):
    """A named config the environment selects: sizing, a cloud provider, a region. Each profile
    is its bindings in JSON, by dotted name, as `profile` writes them."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["profile"] = "profile"
    variable: str = "EFFECTIVE_PROFILE"
    profiles: dict[str, dict[str, Any]]


def profile(config: Config) -> dict[str, Any]:
    """A config's bindings as a `Profile` holds them. A profile binds every name it holds, so a
    name it only declares is `UnboundName`: declare it in the base."""
    if unbound := set(config.schemas) - set(config.values):
        raise UnboundName(tuple(unbound))
    return {".".join(at): as_json(value) for at, value in sorted(config.values.items())}


class UnknownProfile(CompositionRefused):
    """The environment selects a profile the source does not hold. The selector's text is left
    out, as a refused variable's is: it may be a credential set by mistake."""

    def __init__(self, variable: str, known: tuple[str, ...]) -> None:
        super().__init__(variable, known)
        self.variable, self.known = variable, known

    def __str__(self) -> str:
        return f"{self.variable} names none of {', '.join(self.known)}"


class Unparsed(CompositionRefused):
    """A variable whose text its name's schema refuses. The text is left out: it may be a
    credential."""

    def __init__(self, at: Path, schema: Schema, variable: str) -> None:
        super().__init__(at, schema, variable)
        self.at, self.schema, self.variable = at, schema, variable

    def __str__(self) -> str:
        return f"{self.variable} does not read as {'.'.join(self.at)}'s {self.schema!r}"


class ReadRefused(BaseModel):
    """A refusal the read recorded, to be raised again from the tape."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["unparsed", "unknown_profile"]
    variable: str
    name: str | None = None
    spelling: Any = None
    known: tuple[str, ...] = ()

    @classmethod
    def of(cls, refusal: Unparsed | UnknownProfile) -> ReadRefused:
        match refusal:
            case Unparsed(at=at, schema=schema, variable=variable):
                name = ".".join(at)
                return cls(kind="unparsed", variable=variable, name=name, spelling=spelled(schema))
            case UnknownProfile(variable=variable, known=known):
                return cls(kind="unknown_profile", variable=variable, known=known)
            case unreachable:
                assert_never(unreachable)

    def raised(self) -> Unparsed | UnknownProfile:
        match self:
            case ReadRefused(kind="unparsed", name=str() as name):
                return Unparsed(path(name), unspelled(self.spelling), self.variable)
            case ReadRefused(kind="unknown_profile"):
                return UnknownProfile(self.variable, self.known)
            case _:
                raise ValueError(self)


class ReadRequest(BaseModel):
    """The `config.read` tool's arguments: what to read, where, and at which schemas."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    subject: str
    source: Environ | Profile = Field(discriminator="kind")
    schemas: dict[str, Any]


class ConfigWire(BaseModel):
    """What a read found, as recorded: each binding in JSON by dotted name, the profile it chose,
    if it chose one, or the refusal it met."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    bindings: dict[str, Any] = {}
    chosen: str | None = None
    refused: ReadRefused | None = None


def pin(subject: str, source: Environ | Profile, base: Config, *, layer: str) -> Effect[Config]:
    """`base` with what `source` holds for its declared names as the layer `layer`, read by a
    checkpointed `config.read` call named `config:{subject}`."""
    request = ReadRequest(
        subject=subject,
        source=source,
        schemas={".".join(at): spelled(schema) for at, schema in sorted(base.schemas.items())},
    )
    call = CallTool(name=READ, args=request.model_dump(mode="json"), result_schema=ConfigWire)
    found = yield from step(compose_key(t"config:{Name(subject)}"), call)
    wire = ConfigWire.model_validate(found)
    if wire.refused is not None:
        raise wire.refused.raised()
    if undeclared := [at for at in map(path, wire.bindings) if at not in base.schemas]:
        raise Undeclared(undeclared, layer)
    return over(base, union(*_bound(base, wire)), layer=layer)


def _bound(base: Config, wire: ConfigWire) -> list[Config]:
    """Each recorded binding at the base's schema."""
    return [
        given(name, from_json(at, base.schemas[at], raw), base.schemas[at])
        for name, raw in sorted(wire.bindings.items())
        if (at := path(name)) in base.schemas
    ]
