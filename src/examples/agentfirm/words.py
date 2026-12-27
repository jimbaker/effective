"""The firm's amounts, dates, and names as a person writes them."""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from effective.markdown import plain

from .sla.contract import Cents, amount


def dollars(cents: Cents) -> str:
    return plain(t"${amount(cents):,.2f}")


def figure(cents: Cents) -> str:
    """An amount in a tile or a sentence, without cents that say nothing."""
    return dollars(cents).removesuffix(".00")


def credit_memo(amount: Decimal) -> str:
    """A credit in dollars, or that there is none."""
    given = plain(t"${amount:,.2f}").removesuffix(".00")
    return plain(t"a credit of {given}") if amount else "no credit"


def listed(names: Sequence[str]) -> str:
    """Several names in a sentence: `a`, `a and b`, or `a, b, and c`."""
    match names:
        case [] | [_]:
            return "".join(names)
        case [first, second]:
            return plain(t"{first} and {second}")
        case [*earlier, last]:
            return plain(t"{', '.join(earlier)}, and {last}")
        case unreachable:
            raise AssertionError(unreachable)


def written(on: str) -> str:
    """A recorded date as a person writes it, or as it was recorded when it is not a date."""
    try:
        return day(date.fromisoformat(on))
    except ValueError:
        return on


def day(on: date | None) -> str:
    return "no date" if on is None else plain(t"{on:%B} {on.day}, {on.year}")


def spoken(name: str | None) -> str:
    """An office's or an ending's name, without the hyphens a key needs."""
    return "no one" if name is None else name.replace("-", " ")
