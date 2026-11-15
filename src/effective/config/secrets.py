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

A `Credentials` is handed to that adapter, and the adapter is kept from what a model or agent
step can call. An adapter says it holds one by subclassing `Credentialed`, and each place where a
model's choice reaches a callable refuses one that `credentialed` finds an adapter in, with
`CredentialedTool`, when the callable is registered:

| where | what is checked |
|---|---|
| `effective.interpreters.tools.make_tool_runner` | an agent's tools and subagents |
| `effective.monty.MontyEngine` | the host functions code a model writes can call |
| `effective.react.Tool` | the observer that renders a typed tool's result |
| `typed_act`, `code_act` | the fallback, and what `bind` supplies |
| an agent run, by any entry | its loop's callbacks and `answer`, before its first model call |

The search follows what turns an adapter into a callable and what holds it in the open:

| it looks through | it reads |
|---|---|
| a bound method | its object and its function |
| a function | its closure, its defaults and the function it wraps |
| `functools.partial` | its function and its arguments |
| a `list`, `tuple`, `set` or mapping; a dataclass | what each holds |
| a pydantic model | its fields, extras and private attributes |

Anything else is opaque to it, so these reach a credential unseen: an adapter that does not
subclass `Credentialed`; a provider closed over bare; an adapter held by another kind of object
(a callable object, a `functools.cache` wrapper, a `staticmethod` object, a `UserList`) or
named as a module global; an adapter placed in a registered table or a captured object after the
check; and a handler-side world, such as the agent firm's, that a model's tool call reaches when
an agent runs under that world's interpreter.
"""

import functools
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import fields, is_dataclass
from string.templatelib import Template
from types import FunctionType, MethodType
from typing import Any, Protocol, assert_never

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
    attempt. Providers (the environment, a file, a secret manager) plug in here;
    `effective.config.stores` builds one from a config naming a store for each scope."""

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


class Credentialed:
    """An adapter that resolves credentials through a `Credentials`, to call an outside service.
    Subclassing it keeps the adapter out of an agent's tools."""


class CredentialedTool(Exception):
    """An agent's tool that reaches a `Credentialed` adapter."""

    def __init__(self, name: str, adapter: Credentialed) -> None:
        super().__init__(name, adapter)
        self.name, self.adapter = name, adapter

    def __str__(self) -> str:
        kind = type(self.adapter).__name__
        return f"the tool {self.name!r} reaches {kind}, which resolves credentials"


def credentialed(value: Any) -> Credentialed | None:
    """A `Credentialed` adapter `value` reaches, whichever the walk finds first, through bound
    methods, closures, defaults, wrapped functions, partials, containers, pydantic models and
    dataclasses; `None` when it reaches none. Each object is visited once."""
    pending, seen = [value], set()
    while pending:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        match item:
            case Credentialed():
                return item
            case str() | bytes() | int() | float() | None:
                pass
            case Mapping():
                pending += [*item.keys(), *item.values()]
            case list() | tuple() | set() | frozenset():
                pending += item
            case MethodType() | FunctionType() | functools.partial():
                pending += _wrapped(item)
            case BaseModel():
                pending += [*vars(item).values(), *(item.__pydantic_extra__ or {}).values()]
                pending += [*(item.__pydantic_private__ or {}).values()]
            case _ if is_dataclass(item) and not isinstance(item, type):
                pending += [getattr(item, field.name) for field in fields(item)]
            case _:
                pass
    return None


def refuse_credentialed(table: Mapping[str, Any]) -> None:
    """Raise `CredentialedTool` for the first entry of `table` that reaches a `Credentialed`
    adapter. One walk covers the whole table, so parts its entries share are read once."""
    if credentialed(list(table.values())) is None:
        return
    for name, entry in table.items():
        if (adapter := credentialed(entry)) is not None:
            raise CredentialedTool(name, adapter)


def _wrapped(tool: MethodType | FunctionType | functools.partial[Any]) -> list[Any]:
    """What a callable turns into a tool: a bound method's object and function; a function's
    closure, defaults and the function it wraps; a partial's function and arguments."""
    match tool:
        case MethodType():
            return [tool.__self__, tool.__func__]
        case FunctionType():
            closed = []
            for cell in tool.__closure__ or ():
                with suppress(ValueError):  # a cell not yet filled
                    closed.append(cell.cell_contents)
            defaults = [*(tool.__defaults__ or ()), *(tool.__kwdefaults__ or {}).values()]
            return [*closed, *defaults, getattr(tool, "__wrapped__", None)]
        case functools.partial():
            return [tool.func, *tool.args, *tool.keywords.values()]
        case unreachable:
            assert_never(unreachable)
