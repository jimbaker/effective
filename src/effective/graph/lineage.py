"""Op-key sequences: canonicalize them, align them, diff them.

| consumer                              | needs                                                |
|---------------------------------------|------------------------------------------------------|
| **the fork**                          | `compare(base, fork)`, a shared-prefix-aware diff    |
|                                       | over two lineages, so a counterfactual yields an     |
|                                       | answer as well as a second run                       |
| **the locally-in-distribution (LID)** | `equivalent`: the `~_H` of Alex Zhang's "Language    |
| **mapping**                           | model harnesses are compositional generalizers" (see |
|                                       | `wiki/references.md`), under which two runs are      |
|                                       | equivalent when their op-key sequences unify under   |
|                                       | scope renaming                                       |

His post-hoc analysis *approximates* `~_H` with five string metrics over token trajectories.
Here determinism plus injective `op_key` make it a computable projection over recorded state,
with no model calls, embeddings or metric tuning.

Both consumers share an **alignment core** (`align`) and then read **different projections over
different bookkeepers**:

| projection                  | reads                | for                                  |
|-----------------------------|----------------------|--------------------------------------|
| `key_distance`              | *checkpoints*        | the LID metric: a keys-only distance |
| `marginal`, `fork_marginal` | the *ledger* lineage | the fork: a value/usage marginal     |

This module owns the core and both projections.

The checkpoint reader (`Checkpoint`, `keys`, `ENGINE_INTERNAL`, `read_sqlite_task` and the rest)
lives in **`effective.checkpoints`**. This module is *analysis* over what that reader returns, so
the dependency runs `agent` -> `effective`, the allowed direction.

**Every comparison canonicalizes first.** Workflows interpolate the run id into event ids, so a
fork pair diverges at `ledger;r-base:e1` vs `ledger;r-fork-0:e1`, the *first ledger op*; and
`govern:{gate}:{run_id}:{pass}:{occ}:{op}`, `budget-grant:{run_id}:{n}` and run-scoped await names
all carry the run id too. Unscrubbed, two structurally identical runs compare as different
everywhere, and a fork's divergence index points at the first run-scoped key. The CALLER supplies
the scrub tokens: the caller knows which strings are scopes and which are content, and a guesser
that scrubbed a *meaningful* substring would silently equate runs that differ.

It reads recorded state, and its imports are the standard library and `effective`'s own modules.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, assert_never

from effective.counterfactual import FORK_SEALED_KIND, FORKED_KIND, fork_unscoped

# --- canonicalization: what counts as the same key across two runs -----------------------

RUN = "{run}"
"""The placeholder a scrubbed run id becomes. A single stable token, so a canonical key stays
greppable and two runs' keys are literally equal rather than merely 'equivalent'."""


def canonical(
    names: Iterable[str], *, scrub: Sequence[str] | Mapping[str, str] = ()
) -> tuple[str, ...]:
    """Rewrite run-scoped keys into their scope-free form.

    `scrub` names the tokens that are *scope* rather than content: run ids, task ids, message
    ids. A sequence maps every token to `{run}`; a mapping lets a caller distinguish scopes it
    wants to keep apart (`{"r-base": RUN, "trial-7": "{task}"}`). Longest token first, so a run id
    that is a prefix of another cannot half-scrub it."""
    # Each arm of the declared union is a class pattern (`Mapping()`, `Sequence()`), so the
    # match names both input forms.
    match scrub:
        case Mapping():
            table = dict(scrub)
        case Sequence():
            table = {t: RUN for t in scrub}
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead
    ordered = sorted(table, key=len, reverse=True)

    def rewrite(name: str) -> str:
        for token in ordered:
            name = name.replace(token, table[token])
        return name

    return tuple(rewrite(n) for n in names)


# --- the alignment core ------------------------------------------------------------------


@dataclass(frozen=True)
class Alignment:
    """How two op-key sequences relate: the shared core both projections read.

    `shared_prefix` is the count of leading keys that match, the number a FORK reads: a
    well-formed counterfactual shares its base's prefix exactly up to the substitution, so
    `shared_prefix == at` is the fork's own correctness check.

    | the sequences                         | `first_divergence` | `diverged` |
    |---------------------------------------|--------------------|------------|
    | equal                                 | `None`             | False      |
    | one a prefix of the other (a          | `None`             | False      |
    | truncated or extended run)            |                    |            |
    | differ at some index both reach       | that index         | True       |
    """

    a: tuple[str, ...]
    b: tuple[str, ...]
    shared_prefix: int
    first_divergence: int | None

    @property
    def identical(self) -> bool:
        return self.a == self.b

    @property
    def diverged(self) -> bool:
        return self.first_divergence is not None


def align(a: Iterable[str], b: Iterable[str]) -> Alignment:
    """The alignment core: a pure, total walk of the common prefix, with no model calls and no
    embeddings."""
    left, right = tuple(a), tuple(b)
    shared = 0
    for x, y in zip(left, right, strict=False):
        if x != y:
            break
        shared += 1
    diverged = shared < min(len(left), len(right))
    return Alignment(left, right, shared, shared if diverged else None)


def compare(
    a: Iterable[str], b: Iterable[str], *, scrub: Sequence[str] | Mapping[str, str] = ()
) -> Alignment:
    """`align` over canonicalized keys: the form a fork or a cross-run comparison wants.

    Pass the run ids (and any other scope tokens) as `scrub`. Unscrubbed, a fork pair diverges at
    its first ledger op, because the event id embeds the run id."""
    return align(canonical(a, scrub=scrub), canonical(b, scrub=scrub))


def equivalent(
    a: Iterable[str], b: Iterable[str], *, scrub: Sequence[str] | Mapping[str, str] = ()
) -> bool:
    """`~_H`: do these two runs unify under scope renaming?

    Exact: two canonical sequences are equal or they differ. Zhang approximates this relation with
    five string metrics over token trajectories because his harness cannot observe it; here it
    follows from the injective-`op_key` invariant."""
    return compare(a, b, scrub=scrub).identical


# --- projection 1: the keys distance (the LID metric) ------------------------------------


def key_distance(alignment: Alignment) -> int:
    """Edit distance over op keys: how far apart two runs are *structurally*.

    Zhang's Figure 8 over canonical keys instead of estimated token distance. `SequenceMatcher`
    gives the matching blocks; the distance is the number of keys outside them. Exact, symmetric,
    and 0 exactly when the sequences are identical (so `key_distance == 0` iff `equivalent`)."""
    matcher = SequenceMatcher(a=alignment.a, b=alignment.b, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    return (len(alignment.a) - matched) + (len(alignment.b) - matched)


# --- projection 2: the value/usage marginal over the ledger lineage ----------------------
#
# `key_distance` (projection 1) reads the CHECKPOINT bookkeeper for the LID metric. The fork's own
# deliverable reads the other bookkeeper, the ledger lineage, and asks what COMMITTED differently
# ("approve -> commits $42; reject -> ledgers a rejection").


@dataclass(frozen=True)
class Marginal:
    """The fork's deliverable: two lineages, identical up to the fork point, divergent after.

    `shared_prefix` counts the leading events both lineages committed alike (a well-formed
    counterfactual shares its base's prefix). `base_tail` / `fork_tail` are the divergent
    remainders, which are the marginal itself: what the base committed vs what the fork would
    have. A value or cost summary layers on top of the tails; this type keeps the diff structural
    and lets the caller decide what to total."""

    shared_prefix: int
    base_tail: tuple[Mapping[str, Any], ...]
    fork_tail: tuple[Mapping[str, Any], ...]

    @property
    def diverged(self) -> bool:
        return bool(self.base_tail or self.fork_tail)


def fork_marginal(
    base: Sequence[Mapping[str, Any]],
    fork: Sequence[Mapping[str, Any]],
    *,
    child_run_id: str,
    forked_at_event: str,
    key: Callable[[Mapping[str, Any]], str] = lambda row: str(row.get("event_id", "")),
) -> Marginal:
    """The fork's marginal by **ADDRESS**: a caller slices both lineages at `forked_at_event`
    directly.

    `marginal` is the DISCOVERY form: it aligns two arbitrary runs by canonical identity and finds
    where they part. A real `run_fork` lineage has a shape discovery reads wrongly:

    | the fork lineage has                       | so discovery                                |
    |--------------------------------------------|---------------------------------------------|
    | its **genesis** row at index 0, with no    | diverges at the first row                   |
    | counterpart in the base                    |                                             |
    | the shared prefix's ledger rows **seeded**:| finds no shared rows, since the prefix is   |
    | `_record_ledger` runs for none of them, so | absent from the fork lineage ("store the    |
    | they are ABSENT from the fork lineage      | divergence, not a copy of history")         |

    Together they give `shared_prefix == 0`, with the whole base read as divergent.

    Here the fork point is KNOWN, so nothing is discovered:

    | rows                                                     | go to          |
    |----------------------------------------------------------|----------------|
    | the base's, through `forked_at_event` (seeded, referenced| the shared     |
    | by the genesis, committed once)                          | prefix         |
    | the base's, after `forked_at_event`                      | `base_tail`    |
    | the fork's `forked` genesis and `fork_sealed` seal       | dropped        |
    | the fork's, re-committing a shared-prefix event          | dropped        |
    | the fork's, every other                                  | `fork_tail`    |

    Raises `ValueError` when `forked_at_event` is absent from the base: the genesis then names an
    address the base lineage lacks, a provenance error, which is surfaced where aligning at 0
    would hide it.
    """
    base_ids = [key(row) for row in base]
    try:
        boundary = base_ids.index(forked_at_event) + 1
    except ValueError:
        raise ValueError(
            f"forked_at_event {forked_at_event!r} is not in the base lineage "
            f"({len(base)} rows: {base_ids[:6]}{'…' if len(base_ids) > 6 else ''}) — the genesis "
            f"names an address this base does not contain, so the two are not a fork pair."
        ) from None
    shared_ids = set(base_ids[:boundary])
    fork_tail = tuple(
        row
        for row in fork
        # drop the fork's own bookkeeping (genesis, seal): they have no base counterpart …
        if str(row.get("kind")) not in (FORKED_KIND, FORK_SEALED_KIND)
        # … and drop any row that re-commits a SHARED-prefix event. Exact set membership, so
        # `extracted:m11` stays apart from `extracted:m1`, where a prefix test would merge them.
        # A well-formed fork emits none of these (the prefix is seeded, so `_record_ledger`
        # runs for none of it); one appearing means the fork copied history, which
        # `handlers.durable.SeedingCtx` refuses at the source with a `SeedBoundaryError`.
        and fork_unscoped(key(row), child_run_id) not in shared_ids
    )
    return Marginal(
        shared_prefix=boundary,
        base_tail=tuple(base[boundary:]),
        fork_tail=fork_tail,
    )


def marginal(
    base: Sequence[Mapping[str, Any]],
    fork: Sequence[Mapping[str, Any]],
    *,
    key: Callable[[Mapping[str, Any]], str] = lambda row: str(row.get("event_id", "")),
    scrub: Sequence[str] | Mapping[str, str] = (),
) -> Marginal:
    """Diff two ledger lineages past their shared prefix: projection 2, the fork's answer.

    The lineages are aligned by their **canonical event identity** (`key`, run-id `scrub`bed), so a
    fork's run-scoped event ids line up with the base's: the same run-id scrubbing projection 1
    needs. The tails are the ORIGINAL rows (unscrubbed), because the marginal is about their
    *content*: the committed values and their diff.

    **Alignment is by IDENTITY; the payload plays no part.** A decision fork substitutes a value
    AT an event that keeps its id (a `reviewed:*` event, approve in one run, reject in the other),
    so that event ALIGNS and the divergence surfaces at its *consequence* (base commits, fork
    ledgers a rejection), after the substitution.

    | the fork point is             | use                                                  |
    |-------------------------------|------------------------------------------------------|
    | unknown: two arbitrary runs   | `marginal`, the DISCOVERY form                       |
    | recorded (the genesis'        | `fork_marginal`, the ADDRESS form, which slices at   |
    | `forked_at_event`)            | the known boundary and handles the genesis and seal  |
    |                               | rows and the seeded prefix                           |

    A real `run_fork` lineage takes `fork_marginal`; its docstring says why discovery misreads
    one."""
    a = align(
        canonical((key(r) for r in base), scrub=scrub),
        canonical((key(r) for r in fork), scrub=scrub),
    )
    return Marginal(
        shared_prefix=a.shared_prefix,
        base_tail=tuple(base[a.shared_prefix :]),
        fork_tail=tuple(fork[a.shared_prefix :]),
    )


__all__ = [
    "RUN",
    "Alignment",
    "Marginal",
    "align",
    "canonical",
    "compare",
    "equivalent",
    "fork_marginal",
    "key_distance",
    "marginal",
]
