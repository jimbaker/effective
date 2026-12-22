"""The Quint counterexamples the tests replay on the code, and the check that each is still a run
of its model.

Each registration names a model, the property the checker must break in it, for a trace that
removes a guard the design toggle that does, and the test that replays the trace on the code.
Apalache writes the counterexample in the Informal Trace Format (ITF,
https://apalache-mc.org/docs/adr/015adr-trace.html) to `formal/quint/traces/<name>.itf.json`. Each
replaying test receives its registered traces through `tests/_itf.py`'s `replays` and reads their
files through `states`, which refuses a file beside them that no registration names.

A property often has many counterexamples, and Apalache picks among them differently from run to
run, so a fresh trace cannot be compared with the committed one byte for byte. `--check` asks TLC
instead whether the committed trace is still a run of the model. A module appended to the model
matches each recorded state in order. TLC must reach the last one, where the registered property
must fail and every registered observation must hold. Apalache writes the traces because quint's
TLC backend writes no ITF.

Usage:
    uv run python scripts/quint_traces.py            # write the traces, quint in its container
    uv run python scripts/quint_traces.py --host     # the same with the pinned host quint
    uv run python scripts/quint_traces.py --check    # fail unless each committed trace is a run
    uv run python scripts/quint_traces.py NAME...    # write or check only the traces named
"""

import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
MODELS = REPO / "formal" / "quint"
TRACES_DIR = MODELS / "traces"
IMAGE = "effective-formal:0.35.0-0.62.4"  # the image scripts/formal_quint_container.sh runs
NONE_FOUND = "No violation found"  # its report of none: a checker that died gives neither
CONTAINERS = 4  # how many checkers run at once
MEMORY = "3g"  # the most each may take, so a check that outgrows it ends in its own container
HEAP = "-XX:MaxRAMPercentage=60"  # TLC, Node, native memory, and the workdir share the rest
TLC = {"maxHeap": "-Xmx512m", "workers": "1"}  # a followed trace has few states
TLC_CONFIG = "tlc.json"  # where a run finds those settings, beside its model
HOST_QUINT = REPO / "infra" / "formal" / "node_modules" / ".bin" / "quint"
APALACHE_CHECK = REPO / "scripts" / "formal_apalache_check.sh"  # the pinned jar, before a host run
FOUND = (
    "found a counterexample"  # quint's report of a violated invariant, as opposed to a deadlock
)
# TLC's report that it followed a trace to its end. Quint's own line does not show that: quint also
# reports a counterexample when a false `assume` stops TLC before the first state.
BROKEN = "Invariant q_inv is violated"


@dataclass(frozen=True)
class Trace:
    """A counterexample to `invariant` in `model`'s module `main`, which instantiates
    `instance`, with `guarded` replaced by `removed` when the trace removes a guard, replayed on
    the code by the test `replayed_by` (`tests/<file>.py::<function>`), its last state reaching
    each of the model's observations `reaches`. A witness, a property registered to be violated,
    removes none."""

    name: str
    model: str
    main: str
    instance: str
    invariant: str
    replayed_by: str
    reaches: tuple[str, ...] = ()
    max_steps: int = 10
    guarded: str | None = None
    removed: str | None = None

    @property
    def file(self) -> Path:
        """Where the trace is committed."""
        return TRACES_DIR / f"{self.name}.itf.json"


BOUNDED_WAIT_REPLAY = (
    "tests/test_conformance.py::"
    "test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines"
)


WOKEN = """wokenFirst: bool = true
  pure val branchPeeks: bool = false
  pure val branchDecides: bool = true
  pure val wakeGuard: bool = true"""
"""The bounded-wait model's two rules that rest on the engine's `deadline_woke`, a capability a ctx
may lack: `wokenFirst` (the barrier re-arms the woken wait first) and `wakeGuard` (a branch leaves
that wait to the barrier)."""


GATHER_REPLAY = (
    "tests/test_gather_replay.py::"
    "test_each_run_of_the_gather_model_runs_as_the_model_on_both_engines"
)


def _gather(name: str, witness: str, *reaches: str) -> Trace:
    """A run of the gather model that ends done or refused, replayed on both engines."""
    return Trace(
        f"gather_{name}", "gather.qnt", "gather", "gather", witness, GATHER_REPLAY, reaches
    )


GOVERN_REPLAY = (
    "tests/test_govern_replay.py::"
    "test_each_run_of_the_govern_model_runs_as_the_model_on_both_engines"
)


def _govern(name: str, witness: str, *reaches: str) -> Trace:
    """A run of the govern model that ends done or refused, replayed on both engines."""
    return Trace(
        f"govern_{name}", "govern_park.qnt", "govern_park", "govern_park", witness,
        GOVERN_REPLAY, reaches,
    )


RETRY_REPLAY = (
    "tests/test_retry_replay.py::"
    "test_each_run_of_the_retry_model_retries_as_the_model_on_both_engines"
)


def _retry(name: str, witness: str, *reaches: str) -> Trace:
    """A run of the retry model over two steps whose retry runs at once, replayed on both
    engines."""
    return Trace(
        f"retry_{name}", "retry.qnt", "retry", "retry", witness, RETRY_REPLAY, reaches,
    )


BUDGET_REPLAY = (
    "tests/test_budget_replay.py::"
    "test_each_run_of_the_budget_model_decides_as_the_model_on_both_engines"
)


def _budget(name: str, witness: str, *reaches: str) -> Trace:
    """A schedule of the budget model's round, replayed on both engines."""
    return Trace(
        f"budget_{name}", "budget_confluence.qnt", "budget_confluence", "budget_confluence",
        witness, BUDGET_REPLAY, reaches,
    )


REVOCATION_REPLAY = (
    "tests/test_revocation.py::test_each_run_of_the_revocation_model_checks_as_the_model_on_both_engines"
)


def _revocation(where: str, name: str, witness: str, *reaches: str) -> Trace:
    """A run of the revocation model, outside a gather (`seq`) or in a branch, ending with the
    walk over, replayed on both engines."""
    return Trace(
        f"revocation_{where}_{name}",
        "revocation.qnt",
        f"revocation_{where}",
        f"revocation(IN_BRANCH = {'true' if where == 'branch' else 'false'})",
        witness,
        REVOCATION_REPLAY,
        reaches,
        max_steps=16,
    )


OPERATING_REPLAY = (
    "tests/test_operating_laws.py::"
    "test_each_run_of_the_operating_model_decides_as_the_model_on_both_engines"
)


def _operating(name: str, witness: str, *reaches: str) -> Trace:
    """A run of the operating model's two approvers and its cancel, replayed on both engines."""
    return Trace(
        f"operating_{name}", "operating_pipe.qnt", "operating_pipe", "operating_pipe", witness,
        OPERATING_REPLAY, reaches,
    )


def _bounded_wait(name: str, witness: str, *reaches: str) -> Trace:
    """A run of the bounded-wait model that answers every wait, replayed on both engines."""
    model = "branch_bounded_wait"
    return Trace(
        f"{model}_{name}",
        f"{model}.qnt",
        model,
        model,
        witness,
        BOUNDED_WAIT_REPLAY,
        ("reachedDone", *reaches),
        max_steps=14,
    )


TRACES = (
    # Two claims post above the entitlement without the claim on a credit's revision.
    Trace(
        "sla_cap_unguarded",
        "sla_cap.qnt",
        "sla_cap_paper",
        "sla_cap(ENTITLED = 12, AMOUNTS = Set(5, 12, 30), ATTEMPTS = 4)",  # sla_cap_paper's
        "capHolds",
        "tests/test_agentfirm_cap_schedules.py::"
        "test_the_checkers_counterexample_replays_against_the_code_without_its_guard",
        ("reachedBothDone",),
        guarded="design = { atomic: true }",
        removed="design = { atomic: false }",
    ),
    # A late event answers a wait its own deadline woke, on a ctx without `deadline_woke`: the
    # barrier re-arms in branch order and a branch decides even that wait.
    Trace(
        "branch_bounded_wait_unwoken",
        "branch_bounded_wait.qnt",
        "branch_bounded_wait",
        "branch_bounded_wait",
        "timerWakeExpires",
        "tests/test_conformance.py::"
        "test_the_checkers_counterexample_replays_on_a_ctx_without_its_deadline_wake",
        ("reachedArrived", "reachedTimerWoke", "reachedLateEvent"),
        max_steps=14,
        guarded=WOKEN,
        removed=WOKEN.replace("wokenFirst: bool = true", "wokenFirst: bool = false").replace(
            "wakeGuard: bool = true", "wakeGuard: bool = false"
        ),
    ),
    _bounded_wait("all_arrived", "neverDoneAllArrived", "reachedArrived"),
    _bounded_wait("all_expired", "neverDoneAllExpired", "reachedExpired"),
    _bounded_wait("late_arrival", "neverDoneLateArrival", "reachedLateEvent"),
    _bounded_wait("timer_then_event", "neverDoneTimerThenEvent", "reachedTimerWoke"),
    _bounded_wait("sibling_wake", "neverDoneSiblingWake"),
    _gather("done", "neverEndsDone", "reachedDone", "reachedReplay"),
    _gather(
        "done_from_both_open", "neverEndsDoneFromBothOpen", "reachedDone", "reachedBothOpen"
    ),
    _gather("done_after_race", "neverEndsDoneAfterRace", "reachedDone", "reachedWakeRace"),
    _gather(
        "refused_after_wait", "neverEndsRefusedAfterWait", "reachedRefused", "reachedRefusalWaited"
    ),
    _gather(
        "done_after_fault", "neverEndsDoneAfterFault", "reachedDone", "reachedFaultBesidePark"
    ),
    # The wake race on a ctx without `repark` falls to `GatherWakeRace`, the engine's retry, and
    # spends an attempt.
    Trace(
        "gather_race_retries",
        "gather.qnt",
        "gather",
        "gather",
        "raceSpendsNoAttempt",
        "tests/test_gather_replay.py::"
        "test_the_checkers_counterexample_replays_on_a_ctx_without_repark",
        ("reachedWakeRace",),
        guarded='onRace: "repark"',
        removed='onRace: "retry"',
    ),
    _govern("done_on_approvals", "neverEndsDoneOnApprovals", "reachedDone", "reachedTwoDecisions"),
    _govern(
        "done_past_an_unasked_rejection", "neverEndsDonePastAnUnaskedRejection",
        "reachedDone", "reachedUnaskedRejection",
    ),
    _govern("rejected", "neverEndsRejected", "reachedRejection"),
    _govern(
        "rejected_at_the_second_op", "neverEndsRejectedAtTheSecondOp", "reachedRejection",
    ),
    _govern("refused_at_max_passes", "neverEndsAtMaxPasses", "reachedMaxPasses"),
    _govern("unbound", "neverEndsUnbound", "reachedUnbound"),
    _govern("unbound_at_the_second_op", "neverEndsUnboundAtTheSecondOp", "reachedUnbound"),
    _retry(
        "done_after_a_counted_read", "neverDoneAfterACountedRead", "reachedDone"
    ),
    _retry("failed_early_on_the_record", "neverFailsEarlyOnTheRecord", "reachedFailedEarly"),
    _retry("done_on_the_twin", "neverDoneOnTheTwin", "reachedDone"),
    _retry(
        "failed_early_on_a_caught_refusal",
        "neverFailsEarlyOnACaughtRefusal",
        "reachedFailedEarlyOnACaughtRefusal",
    ),
    _retry("refused_after_a_fresh_op", "neverRefusedAfterAFreshOp", "reachedRefused"),
    _retry(
        "done_after_a_lost_write", "neverDoneAfterALostWrite", "reachedRetriedAfterAStoreError"
    ),
    _budget("branch_zero_first", "neverDoneBranchZeroFirst", "reachedDone", "reachedLastRefused"),
    _budget("branch_one_first", "neverDoneBranchOneFirst", "reachedDone", "reachedLastRefused"),
    _budget("interleaved", "neverDoneInterleaved", "reachedDone", "reachedLastRefused"),
    _operating("both_decided", "neverBothDecided", "reachedOneDiscarded"),
    _operating("refused_after_a_decision", "neverRefusedAfterADecision", "reachedRefused"),
    _operating("stood_on_cancelled", "neverStoodOnCancelled", "reachedStoodOnCancelled"),
    _revocation(
        "seq", "revoked_first", "neverEndsRevokedFirst",
        "reachedRevokedFirst", "reachedArrivedOnRecord", "reachedDone",
    ),
    _revocation("seq", "done_after_death", "neverEndsDoneAfterDeath", "reachedDone"),
    _revocation(
        "seq", "late_refusal", "neverEndsLateRefusal",
        "reachedLateRefusal", "reachedArrivedOnRecord",
    ),
    _revocation(
        "branch", "revoked_first", "neverEndsRevokedFirst",
        "reachedRevokedFirst", "reachedArrivedOnRecord", "reachedDone",
    ),
    _revocation("branch", "done_after_death", "neverEndsDoneAfterDeath", "reachedDone"),
    _revocation("branch", "run_then_reread", "neverEndsRunThenReread", "reachedDone"),
    _revocation(
        "branch", "refused_after_lost_read", "neverEndsRefusedAfterLostRead",
        "reachedRefusedAfterLostRead", "reachedArrivedOnRecord",
    ),
)


def unguarded(text: str, trace: Trace) -> str:
    """The model's source with the guard removed, if the trace removes one; the toggle must occur
    exactly once."""
    if trace.guarded is None or trace.removed is None:
        return text
    if text.count(trace.guarded) != 1:
        raise ValueError(f"{trace.model}: {trace.guarded!r} must occur exactly once")
    return text.replace(trace.guarded, trace.removed)


def normalized(itf: str) -> str:
    """The ITF without its creation time, one state to a line, so a diff names the step."""
    doc = json.loads(itf)
    doc["#meta"].pop("description", None)
    head = {k: v for k, v in doc.items() if k != "states"}
    states = ",\n".join(json.dumps(state) for state in doc["states"])
    return json.dumps(head)[:-1] + ', "states": [\n' + states + "\n]}\n"


def literal(value: Any) -> str:
    """An ITF value as a Quint expression."""
    match value:
        case bool():
            return "true" if value else "false"
        case str():
            return json.dumps(value)
        case {"#bigint": digits}:
            return digits
        case {"#tup": items}:
            return "(" + ", ".join(map(literal, items)) + ")"
        case {"#set": items}:
            return "Set(" + ", ".join(map(literal, items)) + ")"
        case {"#map": pairs}:
            return "Map(" + ", ".join(f"{literal(k)} -> {literal(v)}" for k, v in pairs) + ")"
        case list():
            return "[" + ", ".join(map(literal, value)) + "]"
        case dict():
            return "{ " + ", ".join(f"{k}: {literal(v)}" for k, v in value.items()) + " }"
        case _:
            raise ValueError(f"no Quint literal for the ITF value {value!r}")


def body(source: str, module: str) -> str:
    """The text between `module`'s braces in `source`."""
    start = source.index("{", source.index(f"module {module} {{")) + 1
    depth = 1
    for at in range(start, len(source)):
        depth += {"{": 1, "}": -1}.get(source[at], 0)
        if depth == 0:
            return source[start:at]
    raise ValueError(f"module {module} is not closed")


def following(trace: Trace, itf: str, source: str) -> str:
    """A module that runs `trace`'s model only along the committed states: its `followed` is
    violated exactly when the checker reaches the last of them with the invariant broken and each
    observation `trace` reaches holding. Where `main` is a module of its own over the instance,
    its body comes along, so what it declares is in scope."""
    states = json.loads(itf)["states"]
    own = trace.main != trace.instance.split("(", 1)[0]
    imported = body(source, trace.main) if own else f"  import {trace.instance}.*"
    last = len(states) - 1
    arms = [
        f"    all {{ k == {i}, "
        + ", ".join(
            f"{name.rsplit('::', 1)[-1]} == {literal(v)}"
            for name, v in state.items()
            if name != "#meta"
        )
        + " },"
        for i, state in enumerate(states)
    ]
    return "\n".join([
        "",
        "module following {",
        imported,
        "  var k: int",
        "  def committed: bool = any {",
        *arms,
        "  }",
        "  action initT = all { init, k' = 0 }",
        f"  action stepT = all {{ k < {last}, committed, step, k' = k + 1 }}",
        f"  val followed: bool = not(k == {last} and committed and not({trace.invariant})"
        + "".join(f" and {observation}" for observation in trace.reaches)
        + ")",
        "}",
        "",
    ])  # fmt: skip


def quint(model: str, source: str, args: list[str], host: bool) -> tuple[str, str]:
    """Run `quint verify` on `source` saved as `model`, with `args`: the ITF it writes (empty if
    none) and its report."""
    with tempfile.TemporaryDirectory() as tmp:
        spec = Path(tmp)
        (spec / model).write_text(source)
        (spec / TLC_CONFIG).write_text(json.dumps(TLC))
        spec.chmod(0o755)  # the container's user reads both files
        for file in (model, TLC_CONFIG):
            (spec / file).chmod(0o644)
        out = spec / "out.itf.json"
        if host:
            run = subprocess.run(
                [str(HOST_QUINT), "verify", model, *args, f"--out-itf={out}"],
                cwd=spec, capture_output=True, text=True,
            )  # fmt: skip
            return (out.read_text() if out.exists() else ""), run.stdout + run.stderr
        # The container's user cannot write the host's directory: the trace comes back on stdout
        # from the container's own tmpfs, and the report on stderr.
        script = (
            f"cp /spec/{model} /spec/{TLC_CONFIG} /work/ && cd /work && "
            f"quint verify {model} {' '.join(args)} --out-itf=/work/out.itf.json >/work/log 2>&1; "
            "cat /work/out.itf.json 2>/dev/null; cat /work/log >&2"
        )
        run = subprocess.run(
            [
                "podman", "run", "--rm", "--network=none",
                f"--memory={MEMORY}", f"--memory-swap={MEMORY}", "-e", f"JVM_ARGS={HEAP}",
                "-v", f"{spec}:/spec:ro,Z", "--tmpfs", "/work:rw,size=512m",
                "--entrypoint", "sh", IMAGE, "-c", script,
            ],
            capture_output=True, text=True,
        )  # fmt: skip
        return run.stdout, run.stderr


def counterexample(trace: Trace, host: bool) -> str:
    """The checker's counterexample for `trace`, normalized; raise when it finds none."""
    source = unguarded((MODELS / trace.model).read_text(), trace)
    args = [f"--main={trace.main}", f"--invariant={trace.invariant}"]
    itf, report = quint(trace.model, source, [*args, f"--max-steps={trace.max_steps}"], host)
    if FOUND not in report or not itf.strip():
        raise RuntimeError(f"{trace.name}: the checker found no counterexample\n{report}")
    return normalized(itf)


def still_a_run(trace: Trace, itf: str, host: bool) -> bool:
    """Whether TLC can follow the committed `itf` through `trace`'s model to a state that breaks
    its invariant; raise when it gives no verdict."""
    source = unguarded((MODELS / trace.model).read_text(), trace)
    source += following(trace, itf, source)
    args = ["--main=following", "--init=initT", "--step=stepT", "--invariant=followed"]
    backend = ["--backend=tlc", f"--tlc-config={TLC_CONFIG}"]
    _, report = quint(trace.model, source, [*args, *backend], host)
    if BROKEN not in report and NONE_FOUND not in report:
        raise RuntimeError(f"{trace.name}: the checker gave no verdict\n{report}")
    return BROKEN in report


def main() -> int:
    options = {arg for arg in sys.argv[1:] if arg.startswith("--")}
    if unknown := options - {"--host", "--check"}:
        print(f"no option {sorted(unknown)}\n{__doc__}", file=sys.stderr)
        return 2
    host = "--host" in sys.argv[1:]
    check = "--check" in sys.argv[1:]
    if host and not HOST_QUINT.exists():
        print("no pinned quint: run 'just formal-setup' first", file=sys.stderr)
        return 1
    if host and subprocess.run(["bash", str(APALACHE_CHECK), "formal-traces"]).returncode:
        return 1

    def one(trace: Trace) -> bool:
        if not check:
            trace.file.parent.mkdir(exist_ok=True)
            trace.file.write_text(counterexample(trace, host))
            return True
        return trace.file.exists() and still_a_run(trace, trace.file.read_text(), host)

    named = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    if unknown := set(named) - {trace.name for trace in TRACES}:
        print(f"no trace registered as {sorted(unknown)}", file=sys.stderr)
        return 1
    chosen = [trace for trace in TRACES if not named or trace.name in named]
    # A container run shares nothing with another, so they run side by side, each in its own bound
    # of memory. The host's quint starts one Apalache server on a fixed port, so its runs take
    # turns.
    with ThreadPoolExecutor(max_workers=1 if host else CONTAINERS) as pool:
        ok = list(pool.map(one, chosen))
    for trace, good in zip(chosen, ok, strict=True):
        if not good:
            print(
                f"{trace.file.relative_to(REPO)} is no longer a run of {trace.model}: "
                "run just formal-traces",
                file=sys.stderr,
            )
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
