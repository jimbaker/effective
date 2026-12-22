"""The trace writer's parts: removing a model's guard, normalizing the checker's ITF, and spelling
an ITF value in Quint for the check that a committed trace is still a run; and the registry's
hold on the replays: each committed trace is registered, each registration names the test that
replays it, and a test reads a committed trace only through the registry."""

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import _itf as itf  # noqa: E402
import test_agentfirm_cap_schedules  # noqa: E402
import test_conformance  # noqa: E402
import test_revocation  # noqa: E402

from scripts import quint_traces as qt  # noqa: E402

TRACE = qt.Trace(
    "t", "m.qnt", "m", "m", "inv", "tests/t.py::t", guarded="guard: true", removed="guard: false"
)


def test_each_committed_trace_is_registered_and_each_registration_is_committed():
    committed = {path.name for path in qt.TRACES_DIR.glob("*.itf.json")}
    assert committed == {trace.file.name for trace in qt.TRACES}


@pytest.mark.parametrize("trace", qt.TRACES, ids=lambda t: t.name)
def test_each_registered_trace_is_a_collected_case_of_the_test_it_names(trace, request):
    """Each registration's test parametrizes over `_itf.replays`; a trace dropped from its cases,
    or a registration naming a function pytest does not collect, fails here, as does a module
    collection visits and finds no test in. A run that does not visit the test's file, such as
    this file run alone, skips the check."""
    file = trace.replayed_by.split("::")[0]
    assert (_ROOT / file).is_file(), trace.replayed_by
    collected = request.config.stash[itf.COLLECTED]
    if file not in collected.modules:
        pytest.skip(f"{file} is not collected in this run")
    assert trace.name in collected.cases.get(trace.replayed_by, set()), trace.replayed_by


def _observations(model: str) -> set[str]:
    """The observations a model file declares."""
    return set(re.findall(r"\bobservation\s+(\w+)", (qt.MODELS / model).read_text()))


ADAPTERS = [
    test_conformance.BoundedWaitRun,
    test_agentfirm_cap_schedules.UnguardedClaims,
    test_revocation.SequentialRevocation,
    test_revocation.BranchRevocation,
]


@pytest.mark.parametrize("trace", qt.TRACES, ids=lambda t: t.name)
def test_each_observation_a_trace_reaches_is_one_its_model_declares(trace):
    assert set(trace.reaches) <= _observations(trace.model)


@pytest.mark.parametrize("adapter", ADAPTERS, ids=lambda a: a.__name__)
def test_each_observation_an_adapter_lists_is_reached_by_a_trace_it_replays(adapter):
    """`--check` asks the checker that each trace's last state reaches what its registration
    says; here each observation an adapter lists must be among them for a trace of its model."""
    traces = [t for t in qt.TRACES if t.main == adapter.MODEL]
    assert traces, adapter.MODEL
    assert set(adapter.OBSERVATIONS) <= _observations(traces[0].model)
    reached = {observation for t in traces for observation in t.reaches}
    assert set(adapter.OBSERVATIONS) - reached == set()


def test_a_path_beside_the_committed_traces_that_no_registration_names_is_refused(tmp_path):
    spelled = qt.TRACES_DIR / ".." / "traces" / "unregistered.itf.json"
    with pytest.raises(LookupError, match="no registration names it"):
        itf.states(spelled)
    elsewhere = tmp_path / "written.itf.json"
    elsewhere.write_text('{"#meta": {}, "states": [{"x": {"#bigint": "1"}}]}')
    assert itf.states(elsewhere) == [{"x": 1}]


@pytest.mark.parametrize(
    "read",
    [lambda: itf.registered("unregistered"), lambda: itf.replays("tests/t.py::no_such_test")],
    ids=["by-name", "by-test"],
)
def test_a_trace_no_registration_names_is_refused(read):
    with pytest.raises(LookupError, match=r"scripts/quint_traces\.py"):
        read()


@pytest.mark.parametrize(
    "trace", [t for t in qt.TRACES if t.removed is not None], ids=lambda t: t.name
)
def test_each_registered_guard_occurs_once_in_its_model(trace):
    text = (qt.MODELS / trace.model).read_text()
    assert trace.removed in qt.unguarded(text, trace)


def test_a_witness_trace_leaves_its_model_as_written():
    witness = qt.Trace("w", "m.qnt", "m", "m", "inv", "tests/t.py::t")
    assert qt.unguarded("guard: true", witness) == "guard: true"


@pytest.mark.parametrize("source", ["val x = 1", "guard: true guard: true"])
def test_a_guard_absent_or_repeated_is_refused(source):
    with pytest.raises(ValueError, match="exactly once"):
        qt.unguarded(source, TRACE)


def test_the_normalized_trace_drops_its_creation_time_and_keeps_its_states():
    states = [{"x": {"#bigint": "0"}}, {"x": {"#bigint": "1"}}]
    raw = {"#meta": {"format": "ITF", "description": "Created on Mon"}, "vars": ["x"]}
    written = qt.normalized(json.dumps({**raw, "states": states}))
    assert json.loads(written) == {
        "#meta": {"format": "ITF"},
        "vars": ["x"],
        "states": states,
    }
    assert [json.loads(line.rstrip(",")) for line in written.splitlines()[1:-1]] == states


@pytest.mark.parametrize(
    ("itf", "quint"),
    [
        (True, "true"),
        ("read", '"read"'),
        ({"#bigint": "-1"}, "-1"),
        ({"#tup": ["commit", "a"]}, '("commit", "a")'),
        ({"#set": [{"#bigint": "1"}]}, "Set(1)"),
        ({"#map": [["a", {"#bigint": "12"}]]}, 'Map("a" -> 12)'),
        ([{"#bigint": "12"}], "[12]"),
        ({"atomic": False}, "{ atomic: false }"),
    ],
)
def test_each_itf_value_is_spelled_as_quint(itf, quint):
    assert qt.literal(itf) == quint


def test_a_value_itf_cannot_spell_is_refused():
    with pytest.raises(ValueError, match="no Quint literal"):
        qt.literal(1.5)


@pytest.mark.parametrize("jar", [None, b"not the pinned jar"], ids=["missing", "mismatched"])
def test_a_host_run_refuses_before_the_checker_without_the_pinned_apalache(
    jar, tmp_path, monkeypatch, capfd
):
    if jar is not None:
        apalache = next(
            line.split()[1]
            for line in (_ROOT / "infra/formal/PIN.txt").read_text().splitlines()
            if line.startswith("apalache ")
        )
        lib = tmp_path / f".quint/apalache-dist-{apalache}/apalache/lib"
        lib.mkdir(parents=True)
        (lib / "apalache.jar").write_bytes(jar)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(qt, "HOST_QUINT", Path(sys.executable))
    monkeypatch.setattr(sys, "argv", ["quint_traces.py", "--host", "--check"])
    launched = []
    monkeypatch.setattr(qt, "quint", lambda *args: launched.append(args) or ("", ""))
    assert qt.main() == 1
    assert launched == []
    assert "formal-traces: apalache" in capfd.readouterr().err


def test_an_unknown_option_starts_no_checker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A misread option would otherwise write every trace, a model checker for each."""

    def checked(*_: object) -> str:
        raise AssertionError("a checker was started")

    monkeypatch.setattr(qt, "counterexample", checked)
    monkeypatch.setattr(sys, "argv", ["quint_traces.py", "--help"])
    assert qt.main() == 2
    assert "--help" in capsys.readouterr().err


def test_each_container_is_started_with_a_bound_on_its_memory(monkeypatch: pytest.MonkeyPatch):
    started: list[list[str]] = []
    settings: list[dict[str, str]] = []

    def ran(argv: list[str], **_: object) -> SimpleNamespace:
        started.append(argv)
        spec = Path(argv[argv.index("-v") + 1].split(":")[0])
        settings.append(json.loads((spec / "tlc.json").read_text()))
        return SimpleNamespace(stdout="", stderr=qt.NONE_FOUND)

    monkeypatch.setattr(qt.subprocess, "run", ran)
    trace = qt.TRACES[0]
    qt.still_a_run(trace, trace.file.read_text(), host=False)
    (argv,) = started
    assert settings == [{"maxHeap": "-Xmx512m", "workers": "1"}]
    assert "--tlc-config=tlc.json" in argv[-1]
    assert "/spec/tlc.json" in argv[-1]
    assert {"--memory=3g", "--memory-swap=3g"} <= set(argv)
    assert "JVM_ARGS=-XX:MaxRAMPercentage=60" in argv


@pytest.mark.parametrize(
    ("report", "followed"),
    [
        ("Error: Invariant q_inv is violated.\nerror: found a counterexample", True),
        ("Error: Invariant q_inv is violated by the initial state:", True),
        ("[ok] No violation found (439ms).", False),
    ],
    ids=["reached", "reached-at-once", "unreached"],
)
def test_a_trace_is_a_run_when_tlc_reaches_its_last_state(
    report: str, followed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    trace = qt.TRACES[0]
    asked: list[list[str]] = []
    monkeypatch.setattr(qt, "quint", lambda _m, _s, args, _h: asked.append(args) or ("", report))
    assert qt.still_a_run(trace, trace.file.read_text(), host=False) is followed
    assert "--backend=tlc" in asked[0]


@pytest.mark.parametrize(
    "report",
    [
        "Killed",
        "Error: Assumption line 8 of module following is false.\nerror: found a counterexample",
    ],
    ids=["killed", "false-assumption"],
)
def test_a_checker_that_stops_before_following_a_trace_gives_no_verdict(
    report: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A container killed for memory reports no result. A false `assume` stops TLC before the
    first state, and quint reports it as it does a broken invariant."""
    trace = qt.TRACES[0]
    monkeypatch.setattr(qt, "quint", lambda *_: ("", report))
    with pytest.raises(RuntimeError, match="no verdict"):
        qt.still_a_run(trace, trace.file.read_text(), host=False)
