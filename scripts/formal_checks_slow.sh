# The formal checks too slow for every `just formal-verify`, run by `just formal-verify-slow`.
#
# The same format as `scripts/formal_checks.sh`, sourced in its place through FORMAL_REGISTRY.

FORMAL_COUNTEREXAMPLE='Found an issue'

FORMAL_CHECKS=(
    # The write-off with two deaths, 101,329,146 states on 2026-11-16: a successor's own take-back
    # cut short and finished by the next. Lean proves all of `safe` but `withinBound` for any number of deaths,
    # so what this adds is that no run with two deaths reaches the chain's bound.
    "verify write_off.qnt --main=write_off_all --invariant=safe --max-steps=200 --backend=tlc"
)
FORMAL_EXPECT_VIOLATION=()
FORMAL_TEETH=()
