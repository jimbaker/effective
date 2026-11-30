# Distinct operations get distinct names

**Rests on.** No earlier sketch's lemma. It answers a question [`replay`](../sketches/replay.md)
raises: replay's rules read the tape by name, so replay is correct only if distinct ops have
distinct names. Replay's theorems take names as given, and this claim discharges that obligation
for the walk that names ops; [`name-encoding`](name-encoding.md) does so for the string a name is
stored under.

**Claim.** The walk gives every op it places in a run a structured key of its own (frames,
identity, occurrence), however the run's gathers, races, and scopes nest. Dropping a gather's
ordinal or a placement's occurrence makes two places share a key.

**Example.** A run has two gathers of one branch each, and each branch runs the tool step `a`.
The walk hands the gathers the ordinals $0$ and $1$, so the two steps are placed at
`gather:0,0;step;tool:a` and `gather:1,0;step;tool:a`. Without the ordinal both are placed at
one key, and the second gather replays the first one's result. A step run twice in one thread
is placed at `step;tool:a` and then `step;tool:a#2`.

**Statement.** A workflow tree is a list of ops: a step with its identity $n$, a sleep, a gather
or a race of branches (each a list of ops), and a scope of an atom $a$ over a body. The walk
keeps one position $\sigma$ per thread of control: the next gather, race, and sleep ordinals, and
the count $c_\sigma(F, n)$ of earlier placements of each full key, frames $F$ and identity $n$.
Walking under the thread's frames $F$, it

- places a step at $\langle F, n, c_\sigma(F, n) + 1\rangle$ and raises the count;
- places a sleep as the step `sleep:{s}`, $s$ the thread's sleep ordinal;
- runs branch $i$ of a gather with ordinal $g$ as a fresh thread under
  $F \cdot \mathsf{gather}(g, i)$;
- runs branch $i$ of a race with ordinal $r$ as a fresh thread under $F \cdot \mathsf{race}(r, i)$,
  and records the race's choice and endings under $F \cdot \mathsf{race}(r)$;
- runs a scope's body in the same thread under $F \cdot a$.

`walk_nodup`: for every tree, the keys the walk places from a fresh thread are pairwise distinct,
as structured keys.

**Proof.** The walk's theorem follows from a stronger statement (`walk_ok`, `walkOp_ok`,
`branches_ok`), proved by induction on the tree, mutual over an op, a list of ops, and a list of
branches. Every key a thread places while its position moves from $\sigma$ to $\sigma'$ lies under
the thread's frames $F$, and sits in that span of the thread's numbering. Past $F$ and the scopes
after it, a key either has no frame, and then the thread placed it itself, at an occurrence in
$(c_\sigma, c_{\sigma'}]$ for its full key; or its first frame is a gather's or a race's, whose
ordinal lies in $[\sigma, \sigma')$ for that series (`Span`, `lead`). The ordinals and counts only
grow (`Grows`), so the spans of two consecutive ops meet at one position and share no key
(`Span.disjoint`). The branches of one op differ at the frame after $F$, and a race's two records
differ from its branches' keys at that frame and from each other by identity.

The witnesses break one rule each and show a collision, checked by `decide`: `twoGathers` read
through `dropOrdinal` for the gather ordinal, and a step placed twice for the occurrence.

**Anchors.** `formal/lean/Effective/Keys.lean`: `Fr`, `Key`, `Op`, `Pos`, `Pos.place`, `walk`,
`walkOp`, `branches`, `walk_nodup`, `walk_ok`, `walkOp_ok`, `branches_ok`, `Span`, `lead`,
`Grows`, `Span.disjoint`, `twoGathers`, `dropOrdinal`.

**Code.** `FramePosition` (`src/effective/keys/frame.py`) is the walk's position: `place` counts
each full key's occurrences, and `next_gather`, `next_race`, and `next_sleep` hand out the
ordinals. Every walk places an op through `place_through` (`src/effective/handlers/base.py`),
starts a fresh position for each branch, and keeps its own for a scope (`RecordingHandler._scope`,
`DurableHandler._run_scoped`, `ReplayHandler._drive`). `compose_key`
(`src/effective/keys/processor.py`) builds an op's key from its typed parts, and `gather_prefix`,
`race_prefix`, `race_choice`, and `race_endings` the frames.

**Tests.** `tests/test_key_walk_conformance.py` reads `KeyVectors.lean`'s vectors, the keys the
walk places for each fixture tree and the keys every run places (the walk with each contested
race's branches cut, `settled`). The recorder's keys, and a completed durable run's checkpoints on
both engines with the engine's sleeps, are distinct keys the walk places and include every key
every run places, less an expired sleep in a branch, which writes no checkpoint; replay replays
the recorder's trace. `tests/test_occurrences.py` checks that every walk, the fork drivers'
included, places a repeated key at `#n`, and refuses a ledger id an author numbered.
`tests/test_conformance.py`:
`test_durable_gather_keys_distinct_across_two_same_shaped_gathers`, the example above, on both
engines.
`tests/test_injective_frames.py` enters one scope twice and checks the two entries are kept
apart: their appends, their approvals, their grants, and their replay after a crash.

**Totality.** `walk` is total by mutual structural recursion on the tree. `walk_nodup` has no
premise.

**Assumptions.**
- The code's walks number ops as `walk` does. The vectors hold the recorder, replay, and both
  engines to it on a finite sample of trees, and `tests/test_occurrences.py` the fork drivers on
  repeats; it is not proved of the Python.

**Exclusions.**
- A step in the model stands for every op the walk places by its own identity, unnumbered. The
  walk places a key that already carries an occurrence as written, and three placements do so,
  outside the model: an await named in a settlement scope, whose occurrence `next_await` counts
  per name; an await of another task's placed park (`Addressing.ABSOLUTE`) or of a substrate
  scope's numbered name, as written by design; and a layer's forward that replays an op, which
  reuses that op's placement (`place_through`), since it is the same op driven again.
- Keys with producers of their own are outside the walk: the run's governance, a respawn's cut,
  a measured budget's grant waits, and an engine's wake bookkeeping. That their strings meet `WF`
  (`tests/test_scope_conformance.py`) does not show they are apart from the walk's keys.
- The model walks every branch of a race to its end; the code stops a loser at its next
  admission, so a run places the model's keys less some of a contested race's branches'.
- Injectivity is about names, not values: two ops that are meant to be one (the same step after
  a code change) get different names if their placement differs, and replay does not match them.

**Leads to.** Branches named apart are what lets each spend its own budget:
[`budget-branches`](../sketches/budget-branches.md).
