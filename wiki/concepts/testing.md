# Testing a workflow

A workflow performs no I/O, so testing it needs no mocks: a handler answers its ops from canned
responses or from a recording. Each question a test asks has its own instrument.

| question | instrument | where |
|---|---|---|
| does it do the right thing on known answers? | `RecordingHandler` with canned responses; assert the result and the trace of ops it yielded | `effective.handlers.recording` |
| is it deterministic, with stable keys? | `ReplayHandler` over that trace: the test oracle | `effective.handlers.replay` |
| what does it do when a person answers in time, or does not? | the same `RecordingHandler`; a wait with a deadline (`await_until`) is answered with `Arrived(payload)` or `Expired()`, and a bare payload is refused | `effective.ops` |
| does a system's deadline fire through its own commands? | `with HeldClock() as clock:` around the commands, and `clock.advance(...)` past the deadline; [time and other nondeterminism](#time-sleeps-and-other-nondeterminism) | `effective.testing` |

## Time, sleeps, and other nondeterminism

A workflow's code between two yields is deterministic. `python -m effective.lint` refuses a
clock read there (`datetime.now`, `time.time`, and their kin) and an import of `random` or
`secrets`; a fresh `uuid4` or `date.today()` is the author's to keep out. Each source of
nondeterminism enters as an op, whose answer the run records and a test supplies:

| source | in the workflow | in a test |
|---|---|---|
| a model's answer | `ask_llm`, `judge`, `select` | canned answers (`RecordingHandler`), or a recording replayed |
| a tool's result, an outside system | `call_tool` | canned answers; a scripted port for a whole system, as the firm scripts its books |
| the current time | a run's params (the request stamps it), or a `call_tool` step that reads it, such as the receipt of a sent email | the value in the params or the canned answer; a scripted tool inside the scope reads the held clock in epoch seconds, `engines.clock_in_force()()`, so a receipt's instant is `datetime.fromtimestamp(engines.clock_in_force()(), UTC)`, returned unchanged on a retry |
| a person's or a system's answer | `await_event`, or `await_until` with a deadline | the payload for a wait with no deadline, and `Arrived(payload)` or `Expired()` for one with a deadline, under the event's name: `{"tool:check": Check(remarks=[]), "reply:A": Arrived("OK")}`; through the commands, `operating.send` |
| a deadline or a sleep | `await_until(..., deadline=)`, `sleep_until(when)`, both absolute and aware | `with HeldClock() as clock:` around the commands, then `clock.advance(...)` |
| a race's deadline | `race(..., deadline=)` | the handler's clock, `handlers.base.race_time`, which the test replaces |
| which branch of a gather finishes first | `gather`, `race`, `quorum` | nothing: each branch's key is its place in the program, never its finishing order |
| an idempotency key | `Minted()` from the task and the step's place, or `Named(fact)` | nothing: both are functions of the run, so a test asserts the key |

Inside `with HeldClock() as clock:`, every SQLite store opened decides about time by `clock`:
`operating.start` records when the run was started, `operating.send` whether a reply came in time,
`operating.work` which runs are ready and which waits have expired, and the park readers which
waits are still answerable. Pass `until_empty=True` to `work`, so it returns once no run is ready
and the test moves the clock on its next line. Hold one clock behind real time and one ahead of
it: a command that read the wall clock would be caught by only one of the two.

<!-- source: tests/test_testing_clock.py -->
```python
    with HeldClock(held_at()) as clock:
        due = clock.at + timedelta(days=14)
        started = operating.start(store, register, "replied", {"due": due})
        operating.work(store, register, until_empty=True)
        assert [found.state for found in operating.runs(store)] == ["waiting"]
        clock.advance(reply_at)
        operating.send(store, "reply", "yes")
        operating.work(store, register, until_empty=True)
```

Count a deadline from something the run recorded, such as the time on an email's receipt, and test
it with time passing between the start and that record (an approval decided days later), since a
test that starts and sends at one instant cannot tell the two apart. A reply sent before the
deadline answers the wait even when a worker takes it up later; one sent at the deadline is late.
An event is kept by its name, so one sent before its wait exists answers that wait when it parks.

A held clock moves only forward, holds instants in UTC, and starts after 1970-01-01; a naive
instant is refused. An engine takes the clock in force when it is opened and keeps it, and a park
reader reads it at each call. The scope is Python's execution context: a task or a thread that
copies the context inside the block keeps reading the held clock, and one copied outside it reads
the wall clock. A Postgres store reads its server's clock, which a test holds with
`absurd.fake_now` on its sessions; inside the scope, opening one raises `ValueError` before it
connects.

A `gather` runs its branches on threads and wakes its event loop through a local socket pair. A
sandbox that refuses writes to that socket stalls a run with a gather even with every answer
canned; run the tests where local sockets are allowed.

## `ReplayHandler` is the strict judge

`ReplayHandler` re-runs a workflow against a recorded trace with no model and no tools, and raises
`ReplayMismatch` when the workflow yields an op under a different key at a position, or a
different number of ops. It compares keys, never payloads: a changed prompt, tool argument or
result type replays clean. That catches what a passing run cannot show:

| a mismatch means | for example |
|---|---|
| the workflow read something outside an op, and it changed which ops it yields | a clock, randomness or shared state that picks a branch; one that only reaches a prompt or an argument replays clean |
| a key moved | an op inside a `gather` or `race` branch placed under a different frame |
| the control flow changed | a new check, a reordered pair of calls, a branch taken differently |

It serves each recorded value as it was recorded, without validating it against a changed result
type, and it runs no layers. [`examples/testing_a_workflow.py`](../../examples/testing_a_workflow.py) shows it pass and then refuse a
changed program.

## Production resume is lenient on purpose

`DurableHandler` resuming a run finds each recorded answer by the op's name, so a small deploy can
carry in-flight runs forward:

| the new code | on resume |
|---|---|
| changes a prompt or a tool argument | served the recorded result |
| swaps two ops | each is served by name |
| inserts an op | the new op runs live, in the middle of the replay |
| changes an op's result type | the recorded value is validated against the new type; the run fails if it does not fit |

So order drift is caught in a test, by `ReplayHandler`, and never at resume. Replaying recorded
production runs through `ReplayHandler` before a deploy would close that gap; it is not built.

## Test roles

A test's role says what a pass proves. The markers are registered in `pyproject.toml` under
`--strict-markers`, and a test that declares no role is a `unit` test: [`tests/conftest.py`](../../tests/conftest.py) marks
it, so a test declares a role only when its pass proves more than one seam.

| marker | a pass means |
|---|---|
| `unit` | one seam works in isolation; overlap with another unit test is waste |
| `spine` | the pieces compose; overlap with unit tests is the point |
| `journey` | a realistic path works end to end |
| `adversarial` | an attack failed; the test owes a mutation check |
| `conformance` | interpreters agree on one model; overlap across them is the design |
| `property` | a law holds over a generated domain; overlap with tests of the same function is expected, and the test names the corners its seeds reach |

## Verifying the substrate

The instruments above test a workflow. The substrate under it is held by more, each answering a
question the others cannot.

| question | instrument | where |
|---|---|---|
| does a run survive a crash anywhere? | crash at every op, before the op and after its thunk runs, and resume; the count of crash points is pinned, so a new op is noticed | [`tests/_conformance.py`](../../tests/_conformance.py) (`at_every_op`, `FaultPosition`), `just pgt-test` |
| do the two engines agree? | one conformance suite through `DurableHandler`, on Absurd and on SQLite | [`tests/_conformance.py`](../../tests/_conformance.py) (the harness), [`tests/test_conformance.py`](../../tests/test_conformance.py) |
| is a gather right in a named order? | the turnstile: it forces the order gather branches commit in, so a test names the schedule it checks | [`tests/_schedules.py`](../../tests/_schedules.py) |
| is it right in every order? | `Turns`: every schedule of a few attempts within a bound on switches, as CHESS bounds preemptions, with a crash at any point | [`tests/_turns.py`](../../tests/_turns.py) |
| does a loop combinator mean what it spells? | each `fixpoint` against a reference spelling by open recursion, on both engines, crashed at every checkpoint | [`tests/test_fixpoint.py`](../../tests/test_fixpoint.py) |
| does a protocol hold over every interleaving? | Quint models checked by Apalache or TLC; beside each model's invariants, checks that must find a counterexample: the state an invariant quantifies over is reachable, a fair run terminates, and a design toggle flipped to a rejected value breaks the invariant it was rejected for | [`formal/quint/`](../../formal/quint/), [`scripts/formal_checks.sh`](../../scripts/formal_checks.sh), `just formal-verify` |
| do names, steps and the ledger hold by proof? | Lean: composed names do not alias (T1), a step is deterministic for a fixed oracle (T2), the ledger only appends (T3) | [`formal/lean/Effective/`](../../formal/lean/Effective/), `just formal` |
| does a test catch the defect it pins? | a mutation check: the code under an `adversarial` test is broken by hand, one check at a time, and the test must fail | the `adversarial` role above |

[concepts/tapes](tapes.md) says what a checkpoint holds and why replay can serve it;
[concepts/forced-schedules](forced-schedules.md) covers what a schedule instrument can decide;
[concepts/enforcer-domain](enforcer-domain.md) covers what a green licenses.
