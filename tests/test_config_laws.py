"""The config combinator's laws, over every config a small grammar generates.

Each name of a small alphabet is absent, declared, or bound to one of two values, so clashes
occur. `union` is a compatible union: associative where defined, with `empty` as identity,
commutative and idempotent. `over` is an ordered update checked against the base's declarations:
it has a right identity, and its update laws replace associativity, which it lacks. Each test
names, in its comments or its assertion, the wrong implementation it refuses.
"""

from itertools import permutations, product

import pytest

from effective.config.combinator import (
    INT,
    Config,
    Conflict,
    Undeclared,
    declare,
    digest,
    empty,
    given,
    over,
    union,
    within,
)

pytestmark = pytest.mark.property


def _configs(names: tuple[str, ...]) -> list[Config]:
    """Every config over `names`: each absent, declared at `INT`, or bound to 1 or 2."""
    states = (None, "declared", 1, 2)
    configs = []
    for chosen in product(states, repeat=len(names)):
        parts = [
            declare(name, INT) if state == "declared" else given(name, state)
            for name, state in zip(names, chosen, strict=True)
            if state is not None
        ]
        configs.append(union(*parts))
    return configs


PAIRS = _configs(("a", "b"))
TRIPLES = _configs(("a", "b", "c"))


def _attempt(compose, *parts):
    """The composition, or the refusal it raises: two attempts agree when both refuse alike."""
    try:
        return compose(*parts)
    except Conflict as refused:
        return ("Conflict", refused.at)


def _histories(config: Config) -> dict[tuple[str, ...], tuple[str, ...]]:
    return dict(config.histories)


def test_union_associates_where_defined_the_variadic_form_included():
    for a, b, c in product(PAIRS, repeat=3):
        flat = _attempt(union, a, b, c)
        left = _attempt(lambda x, y, z: union(union(x, y), z), a, b, c)
        right = _attempt(lambda x, y, z: union(x, union(y, z)), a, b, c)
        composed = [x for x in (flat, left, right) if isinstance(x, Config)]
        # A clash refuses whatever the grouping, though which pair is found first may differ.
        assert len(composed) in (0, 3), (a, b, c)
        assert all(x == flat for x in composed)
        assert all(_histories(x) == _histories(flat) for x in composed)


def test_empty_is_unions_identity():
    for c in TRIPLES:
        assert union(empty, c) == c == union(c, empty) == union(c)


def test_union_commutes_and_is_idempotent():
    for a, b in product(TRIPLES, repeat=2):
        ab, ba = _attempt(union, a, b), _attempt(union, b, a)
        if isinstance(ab, Config):
            assert ab == ba
            assert digest(ab) == digest(ba)
            assert _histories(ab) == _histories(ba)
        else:
            assert not isinstance(ba, Config)
    for c in TRIPLES:
        assert union(c, c) == c


def test_a_clash_refuses_with_the_name_and_both_values():
    with pytest.raises(Conflict) as refused:
        union(given("x", 1), given("x", 2))
    assert (refused.value.at, refused.value.left, refused.value.right) == (("x",), 1, 2)


def test_the_change_wins():
    assert over(given("x", 1), given("x", 2), layer="L").value("x") == 2


def test_over_checks_the_bases_declarations_before_merging():
    with pytest.raises(Undeclared) as refused:
        over(given("x", 1), given("y", 2), layer="L")
    assert (refused.value.names, refused.value.layer) == ((("y",),), "L")


def test_over_does_not_commute():
    a, b = given("x", 1), given("x", 2)
    assert over(a, b, layer="L").values != over(b, a, layer="L").values


def test_over_has_a_right_identity_and_no_left_one():
    for c in TRIPLES:
        assert over(c, empty, layer="L") == c
        assert _histories(over(c, empty, layer="L")) == _histories(c)
    with pytest.raises(Undeclared):
        over(empty, given("x", 1), layer="L")


def test_over_is_not_associative():
    """With `a` binding x and y, `b` binding x and `c` binding y, grouping the updates first
    refuses y: `b` does not declare it."""
    a, b, c = union(given("x", 0), given("y", 0)), given("x", 1), given("y", 1)
    grouped = over(over(a, b, layer="B"), c, layer="C")
    assert (grouped.value("x"), grouped.value("y")) == (1, 1)
    with pytest.raises(Undeclared):
        over(a, over(b, c, layer="C"), layer="B")


def _full(names: tuple[str, ...]) -> Config:
    return union(*(given(name, 0) for name in names))


def test_updates_on_disjoint_names_commute():
    base = _full(("a", "b", "c"))
    updates = [c for c in TRIPLES if c.values]
    for b, c in product(updates, repeat=2):
        if set(b.values) & set(c.values):
            continue
        bc = over(over(base, b, layer="B"), c, layer="C")
        cb = over(over(base, c, layer="C"), b, layer="B")
        assert bc.values == cb.values


def test_a_second_update_reaches_an_overridden_name():
    twice = over(over(given("x", 1), given("x", 2), layer="B"), given("x", 3), layer="C")
    assert twice.value("x") == 3


def test_a_later_update_overwrites_and_history_keeps_both():
    base = _full(("a", "b", "c"))
    for b, c in product([c for c in TRIPLES if c.values], repeat=2):
        if not set(b.values) <= set(c.values):
            continue
        bc = over(over(base, b, layer="B"), c, layer="C")
        assert bc.values == over(base, c, layer="C").values
        assert all(bc.histories[at] == ("B", "C") for at in b.values)


def test_within_distributes_over_union():
    for a, b in product(PAIRS, repeat=2):
        joined = _attempt(union, a, b)
        if isinstance(joined, Config):
            assert within("n", joined) == union(within("n", a), within("n", b))


def test_order_never_reaches_identity_but_list_order_does():
    parts = [given("x", 1), given("y", 2), given("z", 3)]
    assert len({digest(union(*order)) for order in permutations(parts)}) == 1
    assert digest(given("r", {"p": 1, "q": 2})) == digest(given("r", {"q": 2, "p": 1}))
    assert digest(given("l", [1, 2])) != digest(given("l", [2, 1]))
