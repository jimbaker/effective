"""Credentials named by a config and resolved by a handler. A config holds a `SecretRef`, never a
credential, so rotating a credential leaves the config's digest as it was.

    password = credentials(SecretRef(scope="firm", name="odoo", purpose="erp"))   # in a handler
    transport.login(user, password.reveal())                                       # at the call

**The rule.** No credential's value reaches a persisted or logged surface, a model prompt, or an
agent's tools, and a replay needs no credential. What this module enforces is the part a type
can: what an unrevealed `Secret` does on each surface below.

- `repr`, `str`, `format` and `json.dumps(default=str)` read it as `Secret(scope/name)`, with
  no value;
- `to_jsonable_python` refuses it, so a checkpoint, a ledger row, a task's params or result, an
  event and the cache each refuse it;
- a pydantic model holding it refuses to be dumped, with `SecretRecorded`;
- a model call (`AskLLM`, `Judge`) holding it in its prompt or schema refuses to be built, with
  `SecretRecorded`, when `held` can reach it: a prompt changed after the op is built, or a
  secret inside an object `held` does not open, is not caught;
- `pickle` refuses it, with `SecretRecorded`;
- `copy` and `deepcopy` return it: a `Secret` never changes.

So a `Secret` that reaches a durable surface fails the write that would record it, and one that
reaches a log reads as its reference. What no type can guard is the string `reveal` returns:
only an adapter's handler calls it, at the moment it talks to the outside service, and the
adapter carries the obligation not to return, raise or log that string, which its tests check.
A `Credentials` is handed to that adapter, and never to the world a model or agent step reaches;
that separation is the caller's to keep, and nothing here checks it.
"""

from collections.abc import Callable, Mapping
from dataclasses import fields, is_dataclass
from string.templatelib import Template
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, GetCoreSchemaHandler
from pydantic_core import core_schema


class SecretRef(BaseModel):
    """Which credential, for what: the scope that owns it, its name there, and the purpose it is
    resolved for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: str
    name: str
    purpose: str


class SecretRecorded(Exception):
    """A `Secret` reached something that would record it."""

    def __init__(self, ref: SecretRef, surface: str) -> None:
        super().__init__(ref, surface)
        self.ref, self.surface = ref, surface

    def __str__(self) -> str:
        return f"the secret {self.ref.scope}/{self.ref.name} reached {self.surface}"


class Secret:
    """A credential's value, opaque: it reads as its reference, refuses to be recorded, and gives
    up its value only to `reveal`."""

    __slots__ = ("_reveal", "ref")
    ref: SecretRef
    _reveal: Callable[[], str]

    def __init__(self, ref: SecretRef, value: str) -> None:
        object.__setattr__(self, "ref", ref)
        object.__setattr__(self, "_reveal", lambda: value)

    def reveal(self) -> str:
        """The credential, for the one call that sends it to the outside service."""
        return self._reveal()

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(name)

    def __repr__(self) -> str:
        return f"Secret({self.ref.scope}/{self.ref.name})"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __reduce_ex__(self, protocol: Any) -> Any:
        raise SecretRecorded(self.ref, "pickle")

    def __copy__(self) -> Secret:
        return self

    def __deepcopy__(self, memo: Any) -> Secret:
        return self

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        def refused(secret: Secret) -> Any:
            raise SecretRecorded(secret.ref, "a model's dump")

        serialization = core_schema.plain_serializer_function_ser_schema(refused)
        return core_schema.is_instance_schema(cls, serialization=serialization)


class Credentials(Protocol):
    """Resolves a reference to its credential, inside the handler call that needs it, for that
    attempt. Providers (the environment, a file, a secret manager) plug in here."""

    def __call__(self, ref: SecretRef) -> Secret: ...


def held(value: Any) -> Secret | None:
    """A `Secret` inside `value`, whichever the walk reaches first, through mappings (keys too),
    sequences, sets, templates, pydantic models and dataclasses; `None` when it holds none. Each
    object is visited once, so a cycle or a shared part costs one visit. Any other object is
    opaque: what it holds is not looked at."""
    pending, seen = [value], set()
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        match item:
            case Secret():
                return item
            case str() | bytes() | int() | float() | None:
                pass
            case Mapping():
                pending += [*item.keys(), *item.values()]
            case list() | tuple() | set() | frozenset():
                pending += item
            case Template():
                pending += item.values
            case BaseModel():
                pending += [*vars(item).values(), *(item.__pydantic_extra__ or {}).values()]
            case _ if is_dataclass(item) and not isinstance(item, type):
                pending += [getattr(item, field.name) for field in fields(item)]
            case _:
                pass
    return None
