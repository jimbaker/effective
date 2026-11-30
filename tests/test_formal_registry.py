"""The formal gate's registry: every Quint model is checked, and the states it checks are reached.

An invariant holds vacuously on a model whose steps never fire, so each model declares
`observation`s, the states its invariants quantify over, and the registry has quint look for
each: `--search-observations` for all a module declares, which the gate requires reached, or
`--observation=X` for one.
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QUINT = ROOT / "formal" / "quint"
# A module of definitions alone, imported by the models; it has no runs to check or reach.
LIBRARIES = {"common.qnt"}
MODELS = sorted(p.name for p in QUINT.glob("*.qnt") if p.name not in LIBRARIES)

REGISTRIES = ["scripts/formal_checks.sh", "scripts/formal_checks_slow.sh"]


def _registered(array: str, registry: str = REGISTRIES[0]) -> list[str]:
    script = 'source "$2"; declare -n e=$1; printf "%s\\n" "${e[@]}"'
    out = subprocess.run(
        ["bash", "-c", script, "_", array, registry],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in out.stdout.splitlines() if line]


def _model(entry: str) -> str:
    """A check is quint's argv; a guard and a tooth lead with the model and a `|`."""
    return entry.split("|")[0] if "|" in entry else entry.split()[1]


def _declared(model: str, qualifier: str) -> set[str]:
    """The names a model's definitions declare with `qualifier`, comments left out."""
    code = re.sub(r"//.*", "", (QUINT / model).read_text())
    return set(re.findall(rf"^\s*{qualifier}\s+(\w+)", code, re.MULTILINE))


def _modules(model: str) -> dict[str, str]:
    """Each top-level module of a model file, by name, its text with comments left out."""
    code = re.sub(r"//.*", "", (QUINT / model).read_text())
    parts = re.split(r"^module (\w+)", code, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def _visible(model: str, module: str) -> set[str]:
    """The observations a main module collects: its own, and those of the modules of the same
    file it imports unqualified (`import M.*`, or `import M(...).*`)."""
    modules = _modules(model)
    text = modules[module]
    own = set(re.findall(r"^\s*observation\s+(\w+)", text, re.MULTILINE))
    imported = re.findall(r"\bimport\s+(\w+)(?:\(.*?\))?\.\*", text, re.DOTALL)
    return own.union(*(_visible(model, m) for m in imported if m in modules))


def _looked_for() -> set[tuple[str, str]]:
    """(model, observation) for each observation an entry of `FORMAL_CHECKS` looks for."""
    looked = set()
    for e in _registered("FORMAL_CHECKS"):
        model = _model(e)
        main = m.group(1) if (m := re.search(r"--main=(\w+)", e)) else model.removesuffix(".qnt")
        if "--search-observations" in e:
            looked |= {(model, o) for o in _visible(model, main)}
        looked |= {
            (model, o) for o in re.findall(r"--observation=(\w+)", e) if o in _visible(model, main)
        }
    return looked


@pytest.mark.parametrize("library", sorted(LIBRARIES))
def test_a_library_declares_no_state(library: str) -> None:
    code = re.sub(r"//.*", "", (QUINT / library).read_text())
    assert re.findall(r"\b(?:var|action|temporal)\b", code) == []


def test_every_model_has_a_check_that_must_pass() -> None:
    checked = {_model(entry) for entry in _registered("FORMAL_CHECKS")}
    assert MODELS
    assert [m for m in MODELS if m not in checked] == []


def test_every_model_declares_observations_and_an_instance_that_sees_each_looks_for_it() -> None:
    """An observation declared in one instance's module is looked for only by an entry whose
    main module is that instance, or imports it; a name given with `--observation=` counts only
    where the main module declares it."""
    looked = _looked_for()
    unlooked = [
        (m, o)
        for m in MODELS
        for o in sorted(_declared(m, "observation")) or ["(none declared)"]
        if (m, o) not in looked
    ]
    assert unlooked == []


ARRAYS = ["FORMAL_CHECKS", "FORMAL_EXPECT_VIOLATION", "FORMAL_TEETH"]
PROPERTY = re.compile(r"--(invariant|temporal|observation)=\S+")


@pytest.mark.parametrize("registry", REGISTRIES)
@pytest.mark.parametrize("array", ARRAYS)
def test_every_registered_entry_names_a_model(array: str, registry: str) -> None:
    assert [e for e in _registered(array, registry) if _model(e) not in MODELS] == []


@pytest.mark.parametrize("registry", REGISTRIES)
@pytest.mark.parametrize("array", ARRAYS)
def test_every_registered_entry_checks_a_property_on_a_backend_that_runs_it(
    array: str, registry: str
) -> None:
    """With no property quint checks nothing and passes: an entry names one, or its model
    declares an invariant. A temporal property needs TLC: Apalache stops at a `y/N` prompt and,
    with no stdin, exits 0 having checked nothing."""
    unchecked = [
        e
        for e in _registered(array, registry)
        if not (PROPERTY.search(e) or _declared(_model(e), "invariant"))
        or ("--temporal=" in e and "--backend=tlc" not in e)
    ]
    assert unchecked == []


@pytest.mark.parametrize("array", ["FORMAL_EXPECT_VIOLATION", "FORMAL_TEETH"])
def test_a_temporal_run_that_must_break_leaves_the_declared_invariants_out(array: str) -> None:
    """Such a run checks the model's declared invariants too, unless told not to, and a broken
    invariant would then pass for the temporal property's counterexample."""
    entries = _registered(array)
    assert [e for e in entries if "--temporal=" in e and "--no-invariant" not in e] == []
