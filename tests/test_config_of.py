"""`cfg.of`: a model's config, read from its fields, so the model is the one declaration of a
command's options. A field with a default is bound to it, and one without is declared; the
model, read back with `cfg.resolve`, holds its own defaults."""

from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, Field

from effective import config as cfg
from effective.config.combinator import (
    BOOL,
    FLOAT,
    INT,
    STR,
    Mistyped,
    Schema,
    UnboundName,
    bindings,
    list_of,
    optional,
)

type State = Literal["ready", "done"]
type Named = Annotated[str, Field(min_length=1)]


class Inner(BaseModel):
    x: int = 1


@pytest.mark.parametrize(
    ("annotation", "schema"),
    [
        (str, STR),
        (int, INT),
        (float, FLOAT),
        (bool, BOOL),
        (str | None, optional(STR)),
        (Literal["md", "json"], STR),
        (State | None, optional(STR)),
        (list[str], list_of(STR)),
        (list[int] | None, optional(list_of(INT))),
        (Annotated[int, Field(ge=0)], INT),
        (Named, STR),
        (list[Named], list_of(STR)),
    ],
    ids=str,
)
def test_a_field_s_type_gives_its_schema(annotation, schema: Schema):
    class Options(BaseModel):
        x: annotation

    assert cfg.of(Options).schemas == {("x",): schema}


@pytest.mark.parametrize(
    "annotation",
    [
        dict[str, str],
        Inner,
        int | str,
        Literal[1, 2],
        list[dict[str, str]],
        list[list[str]],
        list[str | None],
        bytes,
    ],
    ids=str,
)
def test_a_field_whose_type_no_schema_holds_is_refused_naming_it(annotation):
    class Options(BaseModel):
        kept: int = 0
        x: annotation

    with pytest.raises(Mistyped) as refused:
        cfg.of(Options)
    assert refused.value.at == ("x",)


class Listing(BaseModel):
    store: str
    queue: str = "default"
    format: Literal["md", "json"] | None = None
    tags: list[str] = Field(default_factory=list)


def test_a_field_with_a_default_is_bound_and_one_without_is_declared():
    config = cfg.of(Listing)
    assert bindings(config) == {"format": None, "queue": "default", "tags": []}
    with pytest.raises(UnboundName):
        cfg.resolve(config, Listing)


def test_the_model_read_back_holds_its_own_defaults_and_what_a_layer_sets():
    config = cfg.over(cfg.of(Listing), cfg.given("store", "runs.db"), layer="cli")
    assert cfg.resolve(config, Listing) == Listing(store="runs.db")
    assert cfg.history(config, "store") == ("cli",)
    assert cfg.history(config, "queue") == ()


class Base(BaseModel):
    x: int = 1


class Left(Base):
    pass


class Right(Base):
    x: int = 2


class LeftRight(Left, Right):
    pass


class RightLeft(Right, Left):
    pass


class Wider(Base):
    y: str = "y"


@pytest.mark.parametrize("model", [Base, Right, LeftRight, RightLeft, Wider], ids=str)
def test_an_inherited_model_s_config_is_what_pydantic_makes_of_its_fields(model):
    """The config reads the fields Pydantic settled on, so a diamond takes the default its order
    gives, and `cfg.of` adds no law of inheritance of its own."""
    assert cfg.resolve(cfg.of(model), model) == model()


class Box[T](BaseModel):
    x: T


def test_a_generic_model_s_config_is_its_parameter_s():
    assert cfg.of(Box[int]).schemas == {("x",): INT}
    assert cfg.of(Box[str | None]).schemas == {("x",): optional(STR)}
