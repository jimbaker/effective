# Distinct operations get distinct names

**Needs.** Nothing earlier.

**What can go wrong.** Replay hands an op the answer recorded under its name. Two gathers each
call the tool `a` in their branch 0; a key of the branch index and the tool alone would make the
second call replay the first one's answer. The gathers' ordinals keep them apart:
`gather:0,0;step;tool:a` and `gather:1,0;step;tool:a`.

**Claim.** For every workflow tree of steps, sleeps, gathers, races, and scopes, the model of the
code's walk, started on a fresh thread, places pairwise distinct keys. A key holds the frames the
op runs under (scopes, numbered branches, race records), its identity, and its occurrence, counted
from one among the thread's placements with the same frames and identity.

**Why it holds.** The proof uses mutual induction on the tree, treating an op, a list of ops, and a
list of branches together. Distinct keys within each part are not enough: consecutive parts must
not share one. So the proof tracks where each key sits. Past the thread's frames and its scopes, a
key the thread placed itself has an occurrence above the count at the part's start and at most the
count at its end; any other key's first frame is a gather's or race's, with an ordinal at least the
counter at the start and below it at the end. The counters only grow, and these intervals exclude
opposite ends, so consecutive parts share no key. Gather and race branches start fresh counters,
but each runs under its own branch frame. A scope keeps its thread's counters. A race's `choice`
and `endings` records share a record frame apart from the branch frames, and differ by identity.

**Where it stops.** The theorem is about structured keys; that they stay distinct as stored strings
is [the next sketch](name-encoding.md). The model runs a race's every branch to its end, where the
code can stop a loser early. Pre-numbered placements, a layer's forward of an op it replays, and
bookkeeping keys with their own producers lie outside this walk. Moving an op can change its name.

**Basis.** `walk_nodup` in `formal/lean/Effective/Keys.lean`. `FramePosition`
(`src/effective/keys/frame.py`) and `place_through` do the code's numbering, and
`tests/test_key_walk_conformance.py` holds the recorder, replay, and both engines to the keys
`KeyVectors.lean` emits for a sample of trees: tested, not proved of the Python. The rest is on
the [correspondence page](../correspondence/distinct-names.md).
