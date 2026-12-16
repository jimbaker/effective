"""Configs composed top down, read through this package as `cfg`:

    from effective import config as cfg

    firm = cfg.union(cfg.given("case", "sla-cap"), cfg.given("critic", True))
    live = cfg.over(firm, cfg.given("critic", False), layer="no-critic")
    cfg.resolve(live, Firm)                  # Firm(case='sla-cap', critic=False)

| to             | use                                                                          |
|----------------|------------------------------------------------------------------------------|
| bind, declare  | `given(name, value, schema=None)`, `declare(name, schema)`                   |
| compose        | `union(*parts)`, `over(base, change, layer=L)`, `within(prefix, c)`, `empty` |
| give a schema  | `STR`, `INT`, `FLOAT`, `BOOL`, `SECRET`, `optional`, `list_of`, `record`,    |
|                | `one_of(tag, cases)`, and `map_of`, a family of names when it is declared    |
| name a secret  | `SecretRef(scope=..., name=..., purpose=...)`, which never holds the value   |
| read           | `resolve(config, Model)`, `digest`, `history`, `Config`                      |
| from a model   | `of(Model)`: its fields' defaults bound, the rest declared, at their types   |
| refused, built | `Conflict`, `Mistyped`, `Undeclared`, `NameCollision`, `Malformed`           |
| refused, read  | `UnboundName`, `Undeclared`, `Reshaped`, and the model's `ValidationError`   |

Each combinator's contract is in `effective.config.combinator`. A host value is read into a
config as a recorded layer by `effective.config.pinned.pin`, a credential is resolved through
`effective.config.stores`, and the command line is one more layer through `effective.cli`.

`config_root` and `configured` read the `[tool.effective]` table the lint and gates use; they
import from here but are not part of the config surface above. Nothing here imports a parser, so
a test session reads that table without the lint.
"""

from effective.config.combinator import (
    BOOL,
    FLOAT,
    INT,
    SECRET,
    STR,
    Config,
    Conflict,
    Malformed,
    Mistyped,
    NameCollision,
    Reshaped,
    UnboundName,
    Undeclared,
    declare,
    digest,
    empty,
    given,
    history,
    list_of,
    map_of,
    of,
    one_of,
    optional,
    over,
    record,
    resolve,
    union,
    within,
)
from effective.config.reader import config_root as config_root
from effective.config.reader import configured as configured
from effective.config.secrets import SecretRef

__all__ = [
    "BOOL",
    "FLOAT",
    "INT",
    "SECRET",
    "STR",
    "Config",
    "Conflict",
    "Malformed",
    "Mistyped",
    "NameCollision",
    "Reshaped",
    "SecretRef",
    "UnboundName",
    "Undeclared",
    "declare",
    "digest",
    "empty",
    "given",
    "history",
    "list_of",
    "map_of",
    "of",
    "one_of",
    "optional",
    "over",
    "record",
    "resolve",
    "union",
    "within",
]
