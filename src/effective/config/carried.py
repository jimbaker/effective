"""A run's config, fixed at spawn and carried in its params.

    params = carried({"region": "west"}, layered(deployed, choices, layer="api:builder"))
    engine.spawn("orders", params)
    ...
    config = config_of(params, ORDERS)  # in the task: the config it was spawned with

The host resolves a config's stack of layers, and `carried` writes the result into the params a
run is spawned with, under `CONFIG_PARAM`, as the root a store stamps is written under
`ROOT_PARAM`. A run reads its config from its own params with `config_of`, so a replay reads the
same config and no file or layer added after the spawn reaches it. A new stack takes effect at
the next spawn, and a workflow that builds the next run's config passes it to that spawn. A
respawn carries the workflow's own params to the next generation, this config among them, so a
chain keeps the config it was spawned with unless the workflow passes a new one with `carried`.

The carried config holds each bound value by dotted name, the schema of every declared name, the
schema of each family's members, the layers that set each value, and the digest of the values.
`config_of` rebuilds the config over the schemas and families the task's code declares, with the
members a layer added to a family, and a run whose code declares another set of names, schemas,
or families than the ones it was spawned under is `ConfigDrift`; a run spawned with no config is
`Uncarried`; and a carried config whose values do not have its digest is `DigestMismatch`.
"""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from effective.config.combinator import (
    Config,
    Schema,
    Undeclared,
    bindings,
    digest,
    from_json,
    path,
    spelled,
)
from effective.ops import CONFIG_PARAM
from effective.refusals import CompositionRefused

__all__ = [
    "CONFIG_PARAM",
    "CarriedConfig",
    "ConfigDrift",
    "DigestMismatch",
    "Uncarried",
    "carried",
    "config_of",
]


class CarriedConfig(BaseModel):
    """A resolved config as a run's params hold it: each bound value in JSON and the layers that
    set it, by dotted name; each declared name's schema and each family's members' schema,
    spelled; and the digest of the values."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    schemas: dict[str, Any]
    families: dict[str, Any] = {}
    bindings: dict[str, Any]
    layers: dict[str, list[str]]
    digest: str


class Uncarried(CompositionRefused):
    """A run spawned with no config in its params."""

    def __str__(self) -> str:
        return "the run was spawned with no config"


class ConfigDrift(CompositionRefused):
    """A run whose code declares other names or schemas than the config it was spawned with."""

    def __init__(self, names: tuple[str, ...]) -> None:
        super().__init__(names)
        self.names = names

    def __str__(self) -> str:
        return "the code and the run's config differ at these declarations: " + ", ".join(
            self.names
        )


class DigestMismatch(CompositionRefused):
    """A carried config whose values do not have the digest it carries."""

    def __init__(self, carried: str, computed: str) -> None:
        super().__init__(carried, computed)
        self.carried, self.computed = carried, computed

    def __str__(self) -> str:
        return f"the run's config carries digest {self.carried}, its values {self.computed}"


def carried(params: Mapping[str, Any], config: Config) -> dict[str, Any]:
    """`params` with `config` resolved and carried under `CONFIG_PARAM`."""
    held = CarriedConfig(
        schemas={".".join(at): spelled(schema) for at, schema in sorted(config.schemas.items())},
        families={".".join(at): spelled(item) for at, item in sorted(config.families.items())},
        bindings=bindings(config),
        layers={".".join(at): list(config.histories[at]) for at in sorted(config.values)},
        digest=digest(config),
    )
    return {**params, CONFIG_PARAM: held.model_dump(mode="json")}


def config_of(params: Mapping[str, Any], declared: Config) -> Config:
    """The config a run was spawned with, over the schemas and families `declared` holds, with
    the members a layer added to one of its families at the family's members' schema."""
    if CONFIG_PARAM not in params:
        raise Uncarried()
    held = CarriedConfig.model_validate(params[CONFIG_PARAM])
    families = {".".join(at): item for at, item in declared.families.items()}
    members = {
        name: families[family]
        for name in held.schemas.keys() - {".".join(at) for at in declared.schemas}
        if (family := name.rpartition(".")[0]) in families
        and held.schemas[name] == spelled(families[family])
    }
    schemas: dict[str, Schema] = {
        **{".".join(at): schema for at, schema in declared.schemas.items()},
        **members,
    }
    if drifted := tuple(
        sorted(
            _differing({name: spelled(schema) for name, schema in schemas.items()}, held.schemas)
            | _differing({name: spelled(item) for name, item in families.items()}, held.families)
        )
    ):
        raise ConfigDrift(drifted)
    if undeclared := [path(name) for name in held.bindings if name not in schemas]:
        raise Undeclared(undeclared, CONFIG_PARAM)
    config = Config(
        {path(name): schema for name, schema in schemas.items()},
        {
            path(name): from_json(path(name), schemas[name], raw)
            for name, raw in held.bindings.items()
        },
        {path(name): tuple(layers) for name, layers in held.layers.items()},
        declared.families,
    )
    if digest(config) != held.digest:
        raise DigestMismatch(held.digest, digest(config))
    return config


def _differing(expected: Mapping[str, Any], held: Mapping[str, Any]) -> set[str]:
    """The names declared on one side only, or spelled differently on the two."""
    shared = expected.keys() & held.keys()
    return (expected.keys() ^ held.keys()) | {n for n in shared if expected[n] != held[n]}
