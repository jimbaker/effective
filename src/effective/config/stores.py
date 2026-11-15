"""Where a credential comes from: a store for each scope, chosen by a config.

    config = given("stores.firm", {"kind": "directory", "at": "/run/secrets"})
    credentials = provider(resolve(config, SecretStores))   # handed to the firm's adapter

| store       | holds `SecretRef(scope, name, ...)` as                                 |
|-------------|------------------------------------------------------------------------|
| `environ`   | the environment variable its config names for `name`                   |
| `directory` | the file `{at}/{scope}/{name}` inside `at`, as UTF-8 with one trailing |
|             | newline dropped, as a Docker or Kubernetes secret mount writes it      |

The environment store names each variable in its config, so a credential keeps the variable it
already has (`EFFECTIVE_ODOO_PASSWORD`). The directory store reads a reference whose scope and
name are each a segment, as a config name's are, from a file that resolves inside its directory.
A store without the credential raises `Unresolved`, which names the reference and the store and
carries no exception from the read.

**The host builds the store config and resolves it.** It hands the provider to the adapters and
keeps the store config out of the config the run admits, so the stores' digest is in no manifest
and no tape: one run resolved through two stores writes one tape, and moving a credential from
the environment to a mounted directory changes nothing a replay reads. The store config is built
apart from the run's command line, since a layer there must keep the shape its base declared, and
the two kinds of store have two shapes. A secret manager or a vault is one more kind of store,
and plugs in as a `Credentials` through `by_scope`.
"""

import os
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective.config.combinator import _SEGMENT
from effective.config.secrets import Credentials, Secret, SecretRef


class Unresolved(LookupError):
    """No credential for the reference in the store that serves its scope."""

    def __init__(self, ref: SecretRef, store: str) -> None:
        super().__init__(ref, store)
        self.ref, self.store = ref, store

    def __str__(self) -> str:
        return f"{self.store} holds no credential {self.ref.scope}/{self.ref.name}"


def environ(variables: Mapping[str, str]) -> Credentials:
    """The store that reads, at each call, the variable `variables` names for a reference's
    name."""
    named = dict(variables)

    def resolved(ref: SecretRef) -> Secret:
        if (variable := named.get(ref.name)) is None or (
            value := os.environ.get(variable)
        ) is None:
            raise Unresolved(ref, "the environment")
        return Secret(ref, value)

    return resolved


def directory(at: str | Path) -> Credentials:
    """The store that reads the file `{at}/{scope}/{name}`, at each call, as UTF-8 with its line
    endings kept and one trailing newline dropped. The file must resolve inside `at`: a link
    within the directory is followed, as Kubernetes lays out a mount, and one that leads out of it
    is refused. The check reads the path once and opens it once, so a link changed between the
    two by someone who can write the directory is not caught. A relative `at` is read from the
    working directory when the store is built."""
    root = Path(at).absolute()

    def resolved(ref: SecretRef) -> Secret:
        if not (_SEGMENT.fullmatch(ref.scope) and _SEGMENT.fullmatch(ref.name)):
            raise Unresolved(ref, str(root))
        # Each refusal is raised outside the handler that saw the failure, so no exception holding
        # the file's bytes or the OS's text rides along as its context.
        data = None
        with suppress(OSError):
            path = (root / ref.scope / ref.name).resolve(strict=True)
            if path.is_relative_to(root.resolve(strict=True)):
                data = path.read_bytes()
        value = None
        if data is not None:
            with suppress(UnicodeDecodeError):
                value = data.decode()
        if value is None:
            raise Unresolved(ref, str(root))
        return Secret(ref, value.removesuffix("\n"))

    return resolved


def by_scope(stores: Mapping[str, Credentials]) -> Credentials:
    """The provider that resolves each reference through the store its scope names."""
    held = dict(stores)

    def resolved(ref: SecretRef) -> Secret:
        if (store := held.get(ref.scope)) is None:
            raise Unresolved(ref, "no store")
        return store(ref)

    return resolved


class EnvironStore(BaseModel):
    """A scope's credentials in environment variables, one named for each credential."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["environ"]
    variables: dict[str, str]


class DirectoryStore(BaseModel):
    """A scope's credentials as files under a directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["directory"]
    at: str


type Store = Annotated[EnvironStore | DirectoryStore, Field(discriminator="kind")]


class SecretStores(BaseModel):
    """The stores a host resolves credentials through, by scope: what `resolve` reads a store
    config into."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stores: dict[str, Store]


def _opened(spec: EnvironStore | DirectoryStore) -> Credentials:
    match spec:
        case EnvironStore(variables=variables):
            return environ(variables)
        case DirectoryStore(at=at):
            return directory(at)
        case unreachable:
            assert_never(unreachable)


def provider(stores: SecretStores) -> Credentials:
    """The provider the store config describes."""
    return by_scope({scope: _opened(spec) for scope, spec in stores.stores.items()})
