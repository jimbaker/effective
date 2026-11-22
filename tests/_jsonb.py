"""A value whose JSON Postgres's `jsonb` hands back in another form, and that form."""

AWKWARD = {"b": 1, "a": 2, "aa": 3, "é": 4, "z": -0.0, "n": 1e16, "m": 1.5e3, "f": 0.25}
"""Keys out of jsonb's order, a zero with a sign, and numbers written with an exponent."""

AS_JSONB = (
    "{'a': 2, 'b': 1, 'f': 0.25, 'm': 1500.0, 'n': 10000000000000000, 'z': 0.0, 'aa': 3, 'é': 4}"
)
"""`AWKWARD` as Postgres's `jsonb` hands it back: keys shorter first and then by their UTF-8
bytes, the zero's sign dropped, and `1e+16`, which has no fraction digits, an integer."""
