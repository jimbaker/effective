"""Where a credential comes from: a store for each scope, chosen by a config.

    config = given("stores.firm", {"kind": "directory", "at": "/run/secrets"})
    credentials = provider(resolve(config, SecretStores))   # handed to the firm's adapter

A deployment declares its stores as `STORES` and sets them in its YAML, each scope by its own
key, so a later file replaces one scope's store and keeps the others:

    stores:
      graph: {kind: gcp-secret-manager, project: example-project, secrets: {cert: graph-cert}}
      openai: {kind: dotenv, at: .env, variables: {key: OPENAI_API_KEY}}

| kind                  | holds `SecretRef(scope, name, ...)` as                             |
|-----------------------|--------------------------------------------------------------------|
| `environ`             | the environment variable its config names for `name`               |
| `dotenv`              | the variable its config names for `name`, in a `.env` file         |
| `directory`           | the file `{at}/{scope}/{name}` inside `at`, as UTF-8 with one      |
|                       | trailing newline dropped, as a Docker or Kubernetes secret mount   |
|                       | writes it                                                          |
| `gcp-secret-manager`  | the secret its config names for `name` in a Google Cloud project's |
|                       | secret store (`effective.config.gcp`, the `gcp` extra)             |
| `aws-secrets-manager` | the secret its config names for `name` in AWS Secrets Manager      |
|                       | (`effective.config.aws`, the `aws` extra)                          |

A cloud kind is spelled as its vendor names the service, singular for Google Cloud and plural for
AWS, so it matches the console, the CLI, and the documentation the config's author reads.

Each kind is a `SecretStore`: a model of its config, whose `opened` gives the `Credentials` it
describes. The environment and `.env` stores name each variable in their config, so a credential
keeps the variable it already has (`EFFECTIVE_ODOO_PASSWORD`). The directory store reads a
reference whose scope and name are each a segment, as a config name's are, from a file that
resolves inside its directory. Each store reads at each call, and the cloud stores sign in when
the first secret is read, so a command that reads none needs no identity. A store without the
credential raises `Unresolved`, which names the reference and the store and carries no exception
from the read.

**The host builds the store config and resolves it.** It hands the provider to the adapters and
keeps the store config out of the config the run admits, so the stores' digest is in no manifest
and no tape: one run resolved through two stores writes one tape, and moving a credential from
the environment to a mounted directory changes nothing a replay reads. Another store, such as a
vault, is one more `SecretStore` kind, or a `Credentials` composed through `by_scope`.
"""

import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Annotated, Literal, assert_never

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field

from effective.config import combinator
from effective.config.combinator import _SEGMENT
from effective.config.secrets import Credentials, Secret, SecretRef
from effective.markdown import plain


class Unresolved(LookupError):
    """No credential for the reference in the store that serves its scope."""

    def __init__(self, ref: SecretRef, store: str) -> None:
        super().__init__(ref, store)
        self.ref, self.store = ref, store

    def __str__(self) -> str:
        return f"{self.store} holds no credential {self.ref.scope}/{self.ref.name}"


class Unread(LookupError):
    """A store that could not be read for the reference: it refused the read, it could not be
    reached, or its answer could not be read. `reason` is the status the store answered (403),
    or the name of the failure that kept it from answering (`ConnectError`), and holds nothing
    the read sent or received."""

    def __init__(self, ref: SecretRef, store: str, reason: int | str) -> None:
        super().__init__(ref, store, reason)
        self.ref, self.store, self.reason = ref, store, reason

    def __str__(self) -> str:
        match self.reason:
            case int(status):
                why = f"HTTP {status}"
            case str(failure):
                why = failure
            case unreachable:
                assert_never(unreachable)
        return f"{self.store} could not be read for {self.ref.scope}/{self.ref.name}: {why}"


def environ(variables: Mapping[str, str]) -> Credentials:
    """The store that reads, at each call, the variable `variables` names for a reference's
    name. An empty variable holds no credential, as one that is not set."""
    named = dict(variables)

    def resolved(ref: SecretRef) -> Secret:
        if (variable := named.get(ref.name)) is None:
            raise Unresolved(ref, "the environment")
        if not (value := os.environ.get(variable)):
            raise Unresolved(ref, plain(t"the environment variable {variable}"))
        return Secret(ref, value)

    return resolved


def dotenv(at: str | Path, variables: Mapping[str, str]) -> Credentials:
    """The store that reads, at each call, the variable `variables` names for a reference's name
    from the `.env` file `at`, UTF-8 with or without a byte order mark, taking each value as
    written, with no `${...}` expanded. The file is read and never loaded into the environment. A
    relative `at` is read from the working directory when the store is built."""
    path, named = Path(at).absolute(), dict(variables)

    def resolved(ref: SecretRef) -> Secret:
        # Refused outside the handler, so no decoding error holding the file's bytes rides along.
        value = None
        if (variable := named.get(ref.name)) is not None and path.is_file():
            with suppress(UnicodeDecodeError):
                value = dotenv_values(path, interpolate=False, encoding="utf-8-sig").get(variable)
        if not value:
            raise Unresolved(ref, str(path))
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
                value = data.decode().removesuffix("\n")
        if not value:
            raise Unresolved(ref, str(root))
        return Secret(ref, value)

    return resolved


def by_scope(stores: Mapping[str, Credentials]) -> Credentials:
    """The provider that resolves each reference through the store its scope names."""
    held = dict(stores)

    def resolved(ref: SecretRef) -> Secret:
        if (store := held.get(ref.scope)) is None:
            raise Unresolved(ref, "no store")
        return store(ref)

    return resolved


class SecretStore(BaseModel, ABC):
    """A kind of store, as its config describes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @abstractmethod
    def opened(self) -> Credentials:
        """The store this config describes."""


class EnvironStore(SecretStore):
    """A scope's credentials in environment variables, one named for each credential."""

    kind: Literal["environ"]
    variables: dict[str, str]

    def opened(self) -> Credentials:
        return environ(self.variables)


class DotenvStore(SecretStore):
    """A scope's credentials in a `.env` file, a variable named for each credential."""

    kind: Literal["dotenv"]
    at: str
    variables: dict[str, str]

    def opened(self) -> Credentials:
        return dotenv(self.at, self.variables)


class DirectoryStore(SecretStore):
    """A scope's credentials as files under a directory."""

    kind: Literal["directory"]
    at: str

    def opened(self) -> Credentials:
        return directory(self.at)


class GcpSecretManagerStore(SecretStore):
    """A scope's credentials in a Google Cloud project's secret store, a secret named for each
    credential, read as the host's Application Default Credentials."""

    kind: Literal["gcp-secret-manager"]
    project: str
    secrets: dict[str, str]

    def opened(self) -> Credentials:
        from effective.config import gcp  # the `gcp` extra, imported when a config names it

        return gcp.secret_manager(self.project, self.secrets, token=gcp.application_default())


class AwsSecretsManagerStore(SecretStore):
    """A scope's credentials in AWS Secrets Manager, a secret named for each credential, in
    `region`, read as AWS's tools sign in."""

    kind: Literal["aws-secrets-manager"]
    region: str
    secrets: dict[str, str]

    def opened(self) -> Credentials:
        from effective.config import aws  # the `aws` extra, imported when a config names it

        return aws.secrets_manager(self.secrets, client=aws.default_client(self.region))


type Store = Annotated[
    EnvironStore | DotenvStore | DirectoryStore | GcpSecretManagerStore | AwsSecretsManagerStore,
    Field(discriminator="kind"),
]


class SecretStores(BaseModel):
    """The stores a host resolves credentials through, by scope: what `resolve` reads a store
    config into."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    stores: dict[str, Store]


STORE = combinator.one_of(
    "kind",
    {
        "environ": combinator.record(variables=combinator.map_of(combinator.STR)),
        "dotenv": combinator.record(
            at=combinator.STR, variables=combinator.map_of(combinator.STR)
        ),
        "directory": combinator.record(at=combinator.STR),
        "gcp-secret-manager": combinator.record(
            project=combinator.STR, secrets=combinator.map_of(combinator.STR)
        ),
        "aws-secrets-manager": combinator.record(
            region=combinator.STR, secrets=combinator.map_of(combinator.STR)
        ),
    },
)
"""One store's config as a config declares it, a case for each kind; `Store` reads it."""

STORES = combinator.map_of(STORE)
"""The stores by scope, as a config declares them: a family, so a layer sets the scopes it names
and keeps the rest. `declare("secrets.stores", STORES)` lets a deployment's YAML choose them."""


def provider(stores: SecretStores) -> Credentials:
    """The provider the store config describes."""
    return by_scope({scope: spec.opened() for scope, spec in stores.stores.items()})
