"""What a hole of a template composes: a template, or a list of them.

A part of a template goes in a hole of its own, `t"... {fragment} ..."`. A list whose length is
known only at run time is a comprehension in one hole, `{[t"- {item:data}\n" for item in
items]}`, and a list with a separator between its items is `joined`. Every processor walks
either in place (`effective.channels.render`, `effective.markdown`, `effective.sql.bind`), so
a list of parts keeps the structure of each.

The processors, not their callers, keep a hole's value from becoming structure: a template held
where no processor walks it, and a string where a template belongs, are refused where they are
written.
"""

from collections.abc import Iterable, Iterator, Sequence
from string.templatelib import Interpolation, Template

FRAGMENT = "q"
"""The spec of a hole holding a template, as psycopg spells it (`effective.sql.FRAGMENT_SPEC`)."""


class StrayTemplate(TypeError):
    """A template where no processor walks it: inside a dict, a set, or a list or tuple that also
    holds other values, or bound as one parameter. Shown as its `repr`, its `:data` holes would
    reach a prompt unfenced, so it is refused where it is written."""

    def __init__(self, expression: str, holder: str) -> None:
        """`holder`: what holds the template, a type's name or a phrase."""
        super().__init__(expression, holder)
        self.expression, self.holder = expression, holder

    def __str__(self) -> str:
        return (
            f"{{{self.expression}}} holds a template inside a {self.holder}, where no processor "
            f"walks it. Put each template in a hole of its own, or a list of only templates."
        )


class OneShotIterator(TypeError):
    """An iterator, a generator expression most often, in a hole: a processor would spend it to
    look inside, and show it as `<generator object …>` otherwise. A list comprehension is the
    form that composes."""

    def __init__(self, expression: str, kind: str) -> None:
        super().__init__(expression, kind)
        self.expression, self.kind = expression, kind

    def __str__(self) -> str:
        return (
            f"{{{self.expression}}} holds a {self.kind}, which a processor cannot read without "
            f"spending it. Write a list, [t'...' for ...], in place of (t'...' for ...)."
        )


class NotATemplate(TypeError):
    """A string, or another value, where a template belongs: an f-string's text would be spliced
    in as structure, and its values with it."""

    def __init__(self, where: str, value: object) -> None:
        super().__init__(where, value)
        self.where, self.kind = where, type(value).__name__

    def __str__(self) -> str:
        return f"{self.where} takes a template, a t-string, and was given a {self.kind}."


def nested(value: object, expression: str) -> Sequence[Template] | None:
    """The templates `value`, the value of the hole `expression`, composes in order: itself if
    it is a template, its items if it is a list or tuple of only templates (an empty one composes
    nothing), and `None` for a value that holds no template at any depth. A template held any
    other way is refused (`StrayTemplate`), and so is an iterator, which a processor could not
    read without spending it (`OneShotIterator`)."""
    match value:
        case Template():
            return (value,)
        case list() | tuple() if not value:
            return value
        case Iterator():
            raise OneShotIterator(expression, type(value).__name__)
        # `Template` cannot be subclassed, so its exact type names every template there is
        case list() | tuple() if all(type(item) is Template for item in value):
            return value
        case _ if _holds_template(value, set()):
            raise StrayTemplate(expression, type(value).__name__)
        case _:
            return None


def _holds_template(value: object, seen: set[int]) -> bool:
    """Whether a template sits anywhere inside `value`'s lists, tuples, sets, and dicts."""
    if id(value) in seen:
        return False
    seen.add(id(value))
    match value:
        case Template():
            return True
        case dict():
            return any(_holds_template(item, seen) for item in (*value, *value.values()))
        case list() | tuple() | set() | frozenset():
            return any(_holds_template(item, seen) for item in value)
        case _:
            return False


def flattened(template: Template) -> Iterator[str | Interpolation]:
    """`template`'s strings and holes in order, each nested template's walked in its place, for
    a processor whose grammar is flat (a judgment's state and questions): a nested part reads as
    if it had been written out where it stands. An empty list stays a hole: written out, it
    would be no part at all, and the processor's state would lose a field it reads as data."""
    for item in template:
        match item:
            case str():
                yield item
            case Interpolation(value=value, expression=expression) if parts := nested(
                value, expression
            ):
                for part in parts:
                    yield from flattened(part)
            case Interpolation():
                yield item


def joined(separator: Template, items: Iterable[Template]) -> Template:
    """`items` as one template with `separator` between each two, as `str.join` and psycopg's
    `sql.SQL(", ").join` do::

        clauses = joined(t"\n  AND ", [t"queue = {queue}", t"state = {state}"])
        bind(t"SELECT name FROM tasks WHERE {clauses:q}")

    Each item is a nested hole, so a processor walks it in place, and the separator's text stays
    static text, its line breaks and indentation included. No items give an empty template."""
    if not isinstance(separator, Template):
        raise NotATemplate("joined's separator", separator)
    parts: list[str | Interpolation] = []
    for n, item in enumerate(items):
        if not isinstance(item, Template):
            raise NotATemplate("joined's item", item)
        if n:
            parts.extend(separator)
        parts.append(Interpolation(item, "item", None, FRAGMENT))
    return Template(*parts)


__all__ = [
    "FRAGMENT",
    "NotATemplate",
    "OneShotIterator",
    "StrayTemplate",
    "flattened",
    "joined",
    "nested",
]
