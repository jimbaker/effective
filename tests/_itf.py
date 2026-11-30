"""A model checker's trace in the Informal Trace Format (ITF), read as Python values: the forms
the replayed traces use.

https://apalache-mc.org/docs/adr/015adr-trace.html: an integer is `{"#bigint": "12"}`, a tuple
`{"#tup": [...]}`, a set `{"#set": [...]}`, a map `{"#map": [[key, value], ...]}`, a record a
plain object and a list a plain array. The checker names a variable by its module path,
`sla_cap_paper::sla_cap::last`; here it is named by its last segment, `last`."""

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from scripts.quint_traces import TRACES, TRACES_DIR, Trace  # noqa: E402


@dataclass
class Collected:
    """What a run's collection visited: each module, by its node, even one that yields no test;
    and the names of the traces each collected test runs as cases, by the test's node, before any
    selection, so a run that deselects a case still sees it was collected."""

    modules: set[str] = field(default_factory=set)
    cases: dict[str, set[str]] = field(default_factory=dict)


COLLECTED = pytest.StashKey[Collected]()


class ReplayCases:
    """A pytest plugin recording what collection visited under `COLLECTED` in the config's stash:
    each module it collected, and, as collection ends and before `-k` or `-m` deselects, each
    collected test's `trace` cases."""

    def __init__(self) -> None:
        self.collected = Collected()

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if report.passed and report.nodeid.endswith(".py"):
            self.collected.modules.add(report.nodeid)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, config: pytest.Config, items: list[pytest.Item]):
        for item in items:
            node = self.collected.cases.setdefault(item.nodeid.split("[", 1)[0], set())
            callspec = getattr(item, "callspec", None)
            if callspec is not None and isinstance(trace := callspec.params.get("trace"), Trace):
                node.add(trace.name)
        config.stash[COLLECTED] = self.collected


def registered(name: str) -> Path:
    """The committed trace `scripts/quint_traces.py` registers as `name`; refused when no
    registration names it."""
    for trace in TRACES:
        if trace.name == name:
            return trace.file
    raise LookupError(f"no trace registered as {name!r} in scripts/quint_traces.py")


def replays(node: str) -> list[Trace]:
    """The registered traces whose replaying test is `node` (`tests/<file>.py::<function>`), for
    that test to parametrize over; refused when there are none. `tests/test_quint_traces.py`
    requires, from what `ReplayCases` records, a collected case of `node` for every trace it
    names."""
    if not (found := [trace for trace in TRACES if trace.replayed_by == node]):
        raise LookupError(f"no trace registered as replayed by {node} in scripts/quint_traces.py")
    return found


def value(itf: Any) -> Any:
    """The Python value an ITF value encodes: int, tuple, frozenset, dict, list, str or bool. Set
    elements and map keys must decode to hashable values."""
    match itf:
        case {"#bigint": digits}:
            return int(digits)
        case {"#tup": items}:
            return tuple(value(item) for item in items)
        case {"#set": items}:
            return frozenset(value(item) for item in items)
        case {"#map": pairs}:
            return {value(k): value(v) for k, v in pairs}
        case dict():
            return {k: value(v) for k, v in itf.items()}
        case list():
            return [value(item) for item in itf]
        case _:
            return itf


def states(path: Path) -> list[dict[str, Any]]:
    """The trace's states in order, each variable by its own name. A path in the committed traces'
    directory must be a registered trace's, however it is spelled; a trace elsewhere, such as one
    a test writes for itself, is read as it is."""
    resolved = path.resolve()
    if resolved.is_relative_to(TRACES_DIR.resolve()) and resolved not in {
        trace.file.resolve() for trace in TRACES
    }:
        raise LookupError(f"{path} is committed beside the traces but no registration names it")
    doc = json.loads(path.read_text())
    return [
        {name.rsplit("::", 1)[-1]: value(v) for name, v in state.items() if name != "#meta"}
        for state in doc["states"]
    ]
