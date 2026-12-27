"""Words the example's sentences are made of."""

from collections.abc import Iterable

from effective.markdown import plain


def listed(names: Iterable[str]) -> str:
    """Several names in a sentence: `a`, `a and b`, or `a, b, and c`."""
    match list(names):
        case [first, second]:
            return plain(t"{first} and {second}")
        case [*earlier, last] if earlier:
            return plain(t"{', '.join(earlier)}, and {last}")
        case few:
            return "".join(few)


def fact(cell: str) -> str:
    """A cell's name inside a sentence."""
    return cell.replace("_", " ")
