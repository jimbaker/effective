"""The errors a retry would raise again. A leaf, importing no other `effective` module, so a module
that loads while `effective.api` is still loading (`effective.config.combinator`) can refuse."""


class Unretryable(Exception):
    """An error a retry would raise again, so its task fails on the attempt that raised it."""


class CompositionRefused(ValueError, Unretryable):
    """The substrate refused a COMPOSITION: the `LOUD` cell of the composition table, typed.

    A programming error: the workflow composed something the substrate cannot run, and replay
    makes the refusal deterministic, so a retry would raise it again. Its task fails on the attempt
    that raised it, reported as this error, and a spawned child answers its parent `Failed` first,
    so a joining parent learns which child failed and why instead of waiting on it.

    One base for every composition refusal, so a refusal added later is `Unretryable` by
    construction. It subclasses `ValueError`, so an `except ValueError` at a call site still
    catches one."""
