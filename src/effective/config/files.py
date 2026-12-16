"""A deployment's YAML files and a program's choices as layers over one base.

    BASE_YAML, PROD_YAML = Path("deploy/base.yaml"), Path("deploy/prod.yaml")
    layers = reduce(file_layer, [BASE_YAML, PROD_YAML], ORDERS)
    deployment = deployed(ORDERS, Orders, variable="ORDERS_CONFIG", default=[BASE_YAML])
    next_run = layered(layers, {"workflows": {"orders": {"gate": 25}}}, layer="api:019c")

A config is a stack of layers over a base, and the last layer that sets a name wins (`over`), so
a deployment's files supply defaults and a program that builds the next run's config overrides
them. Both read the same input: a nested mapping whose key paths are declared names,
`workflows.orders.gate`, a key holding a dotted name itself where that reads better. `layered`
turns it into bindings by dotted name and applies them with `over_bindings`, the reader `pin` uses
for the environment, so a value reads the same from a file, a profile, the environment, or a
program. A file's layer is named by its path, so `history` names the file that set each value.

A layer sets only what the base declares: a key path that is neither a declared name nor the
prefix of one is `Undeclared`, an empty mapping included, and a value its schema refuses is
`Mistyped`, a secret's value among them, since a secret's schema admits only a reference.

A file holds a mapping, and `!include NAME` stands for the YAML of the file `NAME`, a path
relative to the including file, read into the including file's layer. The reader refuses, as
`YamlRefused`, an anchor, an alias, a merge key, a key that is not plain text, a key twice in one
mapping, and an include of an absolute path; a layer that spells one name twice, nested and
dotted, is a `NameCollision`. A file that includes itself, directly or through others, is
`IncludeCycle`.

The host reads config files before it starts a run. `deployment_layers` reads the files an
environment variable names, separated by `:` and layered in order, or a default list when the
variable is unset or names none, so a host is pointed at its files the same way wherever it runs;
`deployed` resolves them as the deployment's model. A host that records which deployment a run
was started under takes the layers' digest (`effective.config.digest`).
"""

import os
from collections.abc import Mapping, Sequence
from functools import reduce
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, TypeAdapter

from effective.config.combinator import (
    Config,
    NameCollision,
    Undeclared,
    over_bindings,
    path,
    resolve,
)
from effective.refusals import CompositionRefused

_MAPPING = TypeAdapter(dict[str, Any], config={"strict": True})
_MERGE = "tag:yaml.org,2002:merge"
_TEXT = "tag:yaml.org,2002:str"


class YamlRefused(CompositionRefused):
    """A file using YAML this reader refuses, at the line it starts on."""

    def __init__(self, path: Path, line: int, what: str, key: str | None = None) -> None:
        super().__init__(path, line, what, key)
        self.path = path
        self.line = line
        self.what = what
        self.key = key

    def __str__(self) -> str:
        named = "" if self.key is None else f" ({self.key})"
        return f"{self.path}, line {self.line}: {self.what}{named}"


class IncludeCycle(CompositionRefused):
    """A file that includes itself, directly or through the files it includes."""

    def __init__(self, chain: tuple[Path, ...]) -> None:
        super().__init__(chain)
        self.chain = chain

    def __str__(self) -> str:
        return "a file includes itself: " + " -> ".join(map(str, self.chain))


def layered(base: Config, tree: Mapping[str, Any], *, layer: str) -> Config:
    """`base` with the values `tree` holds, by nested key path, as the layer `layer`. A family's
    member is set by its own key (`secrets.stores.openai`) or among the family's map."""
    families = set(base.families)
    declared = set(base.schemas) | families
    prefixes = {at[:end] for at in declared for end in range(1, len(at))}
    found: dict[str, Any] = {}
    undeclared: list[tuple[str, ...]] = []

    def walk(tree: Mapping[Any, Any], at: tuple[str, ...]) -> None:
        for key, raw in tree.items():
            if not isinstance(key, str):
                raise NameCollision((*at, repr(key)))
            name = (*at, *path(key))
            dotted = ".".join(name)
            settable = name in declared or name[:-1] in families
            match settable, name in prefixes, raw:
                case True, _, _ if dotted in found:
                    raise NameCollision(name)
                case True, _, _:
                    found[dotted] = raw
                case False, True, Mapping():
                    walk(raw, name)
                case _:
                    undeclared.append(name)

    walk(tree, ())
    if undeclared:
        raise Undeclared(undeclared, layer)
    return over_bindings(base, found, layer=layer)


def file_layer(base: Config, path: Path) -> Config:
    """`base` with the values the YAML file at `path` holds, as the layer named by `path`."""
    return layered(base, _MAPPING.validate_python(_read(path, ())), layer=str(path))


def deployment_layers(
    base: Config,
    *,
    variable: str,
    default: Sequence[Path],
    environ: Mapping[str, str] = os.environ,
) -> Config:
    """`base` with the files `environ[variable]` names, separated by `:`, layered over it in
    order, or the files `default` names when it names none."""
    named = [Path(name) for name in environ.get(variable, "").split(":") if name]
    return reduce(file_layer, named or default, base)


def deployed[M: BaseModel](
    base: Config,
    model: type[M],
    *,
    variable: str,
    default: Sequence[Path],
    environ: Mapping[str, str] = os.environ,
) -> M:
    """The deployment `deployment_layers` reads, resolved as `model`."""
    layers = deployment_layers(base, variable=variable, default=default, environ=environ)
    return resolve(layers, model)


def _read(path: Path, reading: tuple[Path, ...]) -> Any:
    """The YAML at `path`, with each `!include` read in its place; `reading` is the chain of files
    that include this one."""
    resolved = path.resolve()
    if resolved in reading:
        raise IncludeCycle((*reading, resolved))
    chain = (*reading, resolved)

    class Loader(yaml.SafeLoader):
        pass

    def include(loader: yaml.SafeLoader, node: yaml.Node) -> Any:
        line = node.start_mark.line + 1
        if not isinstance(node, yaml.ScalarNode):
            raise YamlRefused(path, line, "an include names no file")
        if (named := Path(str(node.value))).is_absolute():
            raise YamlRefused(path, line, "an include names an absolute path")
        return _read(resolved.parent / named, chain)

    Loader.add_constructor("!include", include)
    text = resolved.read_text()
    for event in yaml.parse(text, Loader=Loader):
        _plain(path, event)
    loader = Loader(text)
    try:
        node = loader.get_single_node()
        if node is None:
            return None
        _unique(path, node)
        return loader.construct_document(node)
    finally:
        loader.dispose()


def _plain(path: Path, event: yaml.Event) -> None:
    """Refuse an anchor or an alias: either makes one value stand in two places."""
    line = event.start_mark.line + 1
    if isinstance(event, yaml.AliasEvent):
        raise YamlRefused(path, line, "an alias repeats a value set elsewhere")
    if getattr(event, "anchor", None) is not None:
        raise YamlRefused(path, line, "an anchor marks a value to repeat")


def _unique(path: Path, node: yaml.Node) -> None:
    """Refuse a merge key or a key a mapping holds twice, in `node` and every node under it."""
    match node:
        case yaml.MappingNode(value=pairs):
            seen: set[str] = set()
            for key, value in pairs:
                line = key.start_mark.line + 1
                if key.tag == _MERGE:
                    raise YamlRefused(path, line, "a merge key copies another mapping's keys")
                if not isinstance(key, yaml.ScalarNode) or key.tag != _TEXT:
                    raise YamlRefused(path, line, "a key is not plain text")
                if (spelled := str(key.value)) in seen:
                    raise YamlRefused(path, line, "a key appears twice", spelled)
                seen.add(spelled)
                _unique(path, value)
        case yaml.SequenceNode(value=items):
            for item in items:
                _unique(path, item)
        case _:
            pass
