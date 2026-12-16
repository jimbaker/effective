"""`effective.config.files`: a YAML file, or a mapping a program passes, as one layer over a base,
so a deployment's files and a program's choices stack as one config where the last layer wins."""

from functools import reduce
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from effective.config.combinator import (
    FLOAT,
    INT,
    SECRET,
    STR,
    Mistyped,
    NameCollision,
    Undeclared,
    declare,
    digest,
    given,
    history,
    record,
    union,
)
from effective.config.files import IncludeCycle, YamlRefused, deployed, file_layer, layered
from effective.config.secrets import SecretRef

BASE = union(
    given("store", "sqlite:///firm.db"),
    given("workflows.orders.gate", 40.0, FLOAT),
    given("workflows.orders.llm", {"model": "nano", "cap": 0.1}, record(model=STR, cap=FLOAT)),
    given("runtime.batch", 10, INT),
    declare("secrets.graph_cert", SECRET),
)

BASE_YAML = """\
store: postgresql://db/effective
workflows:
  orders:
    gate: 40
    llm: {model: gpt-5-nano, cap: 0.25}
secrets:
  graph_cert: {scope: gcp, name: graph-cert-pfx, purpose: graph}
"""

PROD_YAML = """\
workflows:
  orders:
    gate: 25
"""


def written(directory: Path, **files: str) -> dict[str, Path]:
    for name, text in files.items():
        (directory / name).write_text(text)
    return {name: directory / name for name in files}


def test_a_file_and_the_mapping_it_holds_are_one_config(tmp_path):
    (base,) = written(tmp_path, base_yaml=BASE_YAML).values()
    from_file = file_layer(BASE, base)
    from_api = layered(
        BASE,
        {
            "store": "postgresql://db/effective",
            "workflows.orders": {"gate": 40, "llm": {"model": "gpt-5-nano", "cap": 0.25}},
            "secrets": {
                "graph_cert": {"scope": "gcp", "name": "graph-cert-pfx", "purpose": "graph"}
            },
        },
        layer="api",
    )
    assert digest(from_file) == digest(from_api)
    assert from_file.value("workflows.orders.gate") == 40.0
    assert from_file.value("secrets.graph_cert") == SecretRef(
        scope="gcp", name="graph-cert-pfx", purpose="graph"
    )


@pytest.mark.parametrize(
    ("over_files", "gate", "layers"),
    [
        ({}, 25.0, ("base_yaml", "prod_yaml")),
        (
            {"workflows": {"orders": {"gate": 10}}},
            10.0,
            ("base_yaml", "prod_yaml", "api:run-1"),
        ),
    ],
    ids=["the overlay over the base", "a program's layer over both files"],
)
def test_the_last_layer_wins_and_history_names_every_layer(tmp_path, over_files, gate, layers):
    files = written(tmp_path, base_yaml=BASE_YAML, prod_yaml=PROD_YAML)
    config = reduce(file_layer, [files["base_yaml"], files["prod_yaml"]], BASE)
    if over_files:
        config = layered(config, over_files, layer="api:run-1")
    named = tuple(
        layer.removeprefix(f"{tmp_path}/") for layer in history(config, "workflows.orders.gate")
    )
    assert config.value("workflows.orders.gate") == gate
    assert named == layers
    assert config.value("runtime.batch") == 10


@pytest.mark.parametrize(
    ("tree", "refused"),
    [
        ({"workflows": {"order": {"gate": 1}}}, Undeclared),
        ({"typo": {}}, Undeclared),
        ({"runtime": {"batch": 20, "typo": {}}}, Undeclared),
        ({1: {}}, NameCollision),
        ({float("inf"): 2}, NameCollision),
        ({"runtime": {"batch": "ten"}}, Mistyped),
        ({"runtime": {"batch": True}}, Mistyped),
        ({"workflows": {"orders": {"gate": True}}}, Mistyped),
        ({"secrets": {"graph_cert": "the certificate itself"}}, Mistyped),
        ({"workflows": {"orders": {"llm": {"model": "nano"}}}}, Mistyped),
    ],
    ids=[
        "a name the base does not declare",
        "an empty mapping under no declared name",
        "an undeclared sibling beside a declared name",
        "a key that is a number",
        "a key that is a float",
        "a value its schema refuses",
        "a boolean at a whole-number schema",
        "a boolean at a float schema",
        "a secret's value",
        "a record short a field",
    ],
)
def test_a_layer_is_checked_against_what_the_base_declares(tree, refused):
    with pytest.raises(refused):
        layered(BASE, tree, layer="api")


def test_an_include_is_read_into_the_file_that_names_it(tmp_path):
    files = written(
        tmp_path,
        base_yaml="workflows:\n  orders:\n    llm: !include llm.yaml\n",
        **{"llm.yaml": "{model: gpt-5-nano, cap: 0.5}\n"},
    )
    config = file_layer(BASE, files["base_yaml"])
    assert config.value("workflows.orders.llm") == {"model": "gpt-5-nano", "cap": 0.5}
    assert history(config, "workflows.orders.llm") == (str(files["base_yaml"]),)


@pytest.mark.parametrize(
    ("files", "refused"),
    [
        ({"a.yaml": "store: !include b.yaml\n", "b.yaml": "!include a.yaml\n"}, IncludeCycle),
        ({"a.yaml": "store: !include /etc/hostname\n"}, YamlRefused),
        ({"a.yaml": "store: !include missing.yaml\n"}, FileNotFoundError),
        ({"a.yaml": "- store\n"}, ValidationError),
        ({"a.yaml": "store: &s x\nruntime: {batch: 1}\n"}, YamlRefused),
        ({"a.yaml": "runtime: &r {batch: 1}\nworkflows: *r\n"}, YamlRefused),
        ({"a.yaml": "runtime:\n  <<: {batch: 1}\n"}, YamlRefused),
        ({"a.yaml": "store: x\nstore: y\n"}, YamlRefused),
    ],
    ids=[
        "an include that names itself again",
        "an include of an absolute path",
        "an include that is missing",
        "a file that is no mapping",
        "an anchor",
        "an alias",
        "a merge key",
        "a key twice",
    ],
)
def test_a_file_that_cannot_be_read_as_a_layer_is_refused(tmp_path, files, refused):
    paths = written(tmp_path, **files)
    with pytest.raises(refused):
        file_layer(BASE, paths["a.yaml"])


@pytest.mark.parametrize(
    "tree",
    [
        {"runtime": {"batch": "wrong"}, "runtime.batch": 20},
        {"runtime.batch": 20, "runtime": {"batch": "wrong"}},
    ],
    ids=["nested first", "dotted first"],
)
def test_one_name_spelled_twice_in_a_layer_is_refused(tree):
    with pytest.raises(NameCollision):
        layered(BASE, tree, layer="api")


def test_an_include_as_a_key_is_refused(tmp_path):
    paths = written(
        tmp_path,
        **{
            "a.yaml": "runtime:\n  ? !include key.yaml\n  : wrong\n  batch: 2\n",
            "key.yaml": "batch\n",
        },
    )
    with pytest.raises(YamlRefused):
        file_layer(BASE, paths["a.yaml"])



class Stored(BaseModel):
    store: str


@pytest.mark.parametrize(
    ("named", "store"),
    [
        (None, "base"),
        ("", "base"),
        ("base.yaml:prod.yaml", "prod"),
        ("prod.yaml:base.yaml", "base"),
    ],
    ids=["unset", "naming none", "in order", "the other order"],
)
def test_a_deployment_is_the_files_its_variable_names_layered_in_order(
    tmp_path, monkeypatch, named, store
):
    monkeypatch.chdir(tmp_path)
    written(tmp_path, **{"base.yaml": "store: base\n", "prod.yaml": "store: prod\n"})
    environ = {} if named is None else {"DEPLOYED": named}
    deployment = deployed(
        given("store", "code"),
        Stored,
        variable="DEPLOYED",
        default=[Path("base.yaml")],
        environ=environ,
    )
    assert deployment.store == store
