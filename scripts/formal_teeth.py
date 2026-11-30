"""Every invariant the formal gate checks has a tooth that breaks it, or a stated reason not to.

An invariant that no flipped design rule can break may be true of the model by construction, and
then it says nothing about the code. A tooth (`FORMAL_TEETH` in the registries) flips one rule
and names the invariant the checker must then find violated. This script lists, for each Quint
model, the invariants the registered checks verify, reads each one down to its conjuncts, and
requires each conjunct to be named by a tooth of that model, or listed in
`formal/quint/README.md` between the untoothed markers with its reason.

| what a check verifies              | the names it claims                                   |
|------------------------------------|-------------------------------------------------------|
| `--invariant=a,b`                  | `a` and `b`                                           |
| no `--invariant=`                  | each `invariant` of the main module and of the        |
|                                    | modules of its file it imports unqualified            |
| `--no-invariant`                   | none                                                  |

The main module is quint's: the one `--main=` names, else the file's only module, else the one
named after the file. The script reads the layout and the arguments the models and registries use
and refuses any other, so what it cannot read is a refusal rather than an omission:

- a module's own declarations sit two spaces into a line of their own, and nothing is exported;
- the main module imports a module of its file whole (`import m(N = 1).*`), whose own
  definitions it then sees (an import is not transitive), or a file that declares no invariant
  (`import common.* from "./common"`);
- a check's and a tooth's arguments are among `ARGUMENT`'s forms, each spelled with `=`.

A name defined
as a conjunction of names (`x and y`, or `all { x, y }`) claims each of them in turn; any other
definition is a property of its own. A check's temporal properties (`--temporal=`) are outside
this script; quint checks its invariants beside them.

A tooth counts for an invariant only when its run checks that invariant alone. Quint checks
several named invariants as their conjunction, so a counterexample shows that one of them broke,
not which; and a run that also checks a temporal property, or disables invariants, can report a
counterexample the invariant had no part in. A tooth that names an invariant beside either is
refused.

Each row has a disposition, `debt` or `settled`, and a reason. A `debt` row is owed a tooth, a
rebuild or a settled reason by the audit of the models against the code, and must
be among `AUDIT_DEBT`, the debt as of the audit's start, so debt cannot grow; the audit closes when
no row is debt. Whether a settled reason is adequate is review's to judge.

The script refuses: an invariant claimed by a check that is neither toothed nor listed; a listed
one a tooth names; a listed one no check claims; a row with no reason, listed twice, or with a
disposition other than the two; a debt row outside `AUDIT_DEBT`; a check whose main module or
named invariant its file does not define; and a layout or import outside the one above.

Usage:
    uv run python scripts/formal_teeth.py   # fail, naming each gap, when one exists
"""

import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
QUINT = REPO / "formal" / "quint"
README = QUINT / "README.md"
REGISTRIES = ["scripts/formal_checks.sh", "scripts/formal_checks_slow.sh"]
UNTOOTHED = "<!-- untoothed: invariants no tooth breaks, each with its reason -->"
UNTOOTHED_END = "<!-- /untoothed -->"
DISPOSITIONS = ("debt", "settled")
KEYWORDS = (
    "val|def|invariant|action|temporal|var|const|import|module|type|run|observation|nondet|assume"
)
# A module's own definitions sit two spaces in; a definition local to a body sits deeper.
DEFINITION = re.compile(
    rf"^  (?:pure\s+)?(?:val|def|invariant)\s+(\w+)\b[^=\n]*=\s*(.*?)"
    rf"(?=^  (?:pure\s+)?(?:{KEYWORDS})\b|^\}}|\Z)",
    re.MULTILINE | re.DOTALL,
)
INVARIANT = re.compile(r"^  invariant\s+(\w+)", re.MULTILINE)
ANY_IMPORT = re.compile(r"^\s*import\b(.*)$", re.MULTILINE)
WHOLE = re.compile(r"\s+(\w+)(?:\(.*?\))?\.\*\s*$")
FROM_FILE = re.compile(r'\s+\w+\.\*\s+from\s+"\./(\w+)"\s*$')
NAMES = re.compile(r"--invariant=([\w,]+)")
ARGUMENT = re.compile(
    r"--(?:backend|main|max-steps|observation|temporal)=\S+|--invariant=[\w,]+"
    r"|--no-invariant|--search-observations"
)
DECLARED = re.compile(r"\binvariant\s+\w+")
CELL_MODEL = re.compile(r"`(\w+\.qnt)`")
CELL_NAME = re.compile(r"`(\w+)`")

AUDIT_DEBT = frozenset(
    {
        ("branch_bounded_wait.qnt", "arrivedMeansEmitted"),
        ("branch_bounded_wait.qnt", "doneAnswersAll"),
        ("branch_bounded_wait.qnt", "inTimeArrives"),
        ("branch_bounded_wait.qnt", "neverExpiresEarly"),
        ("branch_bounded_wait.qnt", "neverSuspendsPastDeadline"),
        ("cash_ownership.qnt", "holderNotRefused"),
        ("plan_license.qnt", "approvedByAnother"),
        ("race.qnt", "exactlyK"),
        ("race_errors.qnt", "answeringAttemptWithinOne"),
        ("race_errors.qnt", "impossibleOnlyWhenHopeless"),
        ("race_errors.qnt", "winnersSucceeded"),
        ("revocation.qnt", "atMostOnce"),
        ("revocation.qnt", "neverRunsRevoked"),
        ("revocation.qnt", "noLateRefusal"),
        ("revocation.qnt", "replayStable"),
        ("revocation.qnt", "revokedFirstNeverRuns"),
        ("write_off.qnt", "nothingAfterWriteOff"),
    }
)
"""The untoothed invariants the audit of the models against the code owes a tooth,
a rebuild or a settled reason, as of 2026-11-25. It only shrinks."""


def registered(array: str, registry: str) -> list[str]:
    """The entries of one registry array, as bash reads them."""
    script = 'source "$2"; declare -n e=$1; printf "%s\\n" "${e[@]}"'
    out = subprocess.run(
        ["bash", "-c", script, "_", array, registry],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    return [line for line in out.stdout.splitlines() if line]


def modules(code: str) -> dict[str, str]:
    """Each module of a model file, by name, its text with comments left out."""
    parts = re.split(r"^module (\w+)", re.sub(r"//.*", "", code), flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def definitions(text: str) -> dict[str, str]:
    """A module's own definitions' bodies, by name, with whitespace runs collapsed."""
    return {name: " ".join(body.split()) for name, body in DEFINITION.findall(text)}


def imports(model: str, text: str, sources: dict[str, str]) -> list[str]:
    """The modules of `model`'s file that a module's `text` imports whole. Raises `ValueError` on
    an import of another form, and on one of another file that declares an invariant."""
    found = []
    for line in ANY_IMPORT.findall(text):
        if (other := FROM_FILE.fullmatch(line)) is not None:
            if DECLARED.search(re.sub(r"//.*", "", sources.get(f"{other.group(1)}.qnt", ""))):
                raise ValueError(f"{model}: `import{line}` brings another file's invariants")
        elif (whole := WHOLE.fullmatch(line)) is not None:
            found.append(whole.group(1))
        else:
            raise ValueError(f"{model}: `import{line}` is an import this script cannot follow")
    return found


def reached(model: str, main: str, sources: dict[str, str]) -> list[str]:
    """`main` and the modules of its file it imports whole, `main` first. An import is not
    transitive: `main` sees an imported module's own definitions, not what that one imports."""
    mods = modules(sources[model])
    for name, text in mods.items():
        if name != main:
            imports(model, text, sources)  # every module's imports are of a form read here
    return [main, *(m for m in imports(model, mods[main], sources) if m in mods and m != main)]


def layout(model: str, code: str) -> None:
    """Refuse an invariant declared anywhere but two spaces into a line of its own, where
    `definitions` reads it, and any export."""
    code = re.sub(r"//.*", "", code)
    if re.search(r"\bexport\b", code):
        raise ValueError(f"{model}: exports a definition, which this script does not follow")
    if len(DECLARED.findall(code)) != len(INVARIANT.findall(code)):
        raise ValueError(f"{model}: declares an invariant other than two spaces into its own line")


def unreadable(checks: list[str], teeth: list[str]) -> list[str]:
    """The checks and teeth whose arguments include a form this script cannot read."""
    found = []
    for entry in checks:
        words = entry.split()
        if words[:1] != ["verify"] or any(not ARGUMENT.fullmatch(w) for w in words[2:]):
            found.append(f"`{entry}`: an argument this script cannot read")
    for entry in teeth:
        fields = entry.split("|")
        words = fields[3].split() if len(fields) > 3 else []
        if len(fields) != 5 or any(not ARGUMENT.fullmatch(w) for w in words):
            found.append(f"`{entry}`: a tooth this script cannot read")
    return found


def conjuncts(body: str) -> list[str] | None:
    """The names a definition conjoins, or `None` when it is not a conjunction of names."""
    inner = re.fullmatch(r"all\s*\{(.*)\}", body)
    parts = [p.strip() for p in (inner.group(1).split(",") if inner else body.split(" and "))]
    parts = [p for p in parts if p]
    if len(parts) > 1 and all(re.fullmatch(r"\w+", p) for p in parts):
        return parts
    return None


def leaves(name: str, defs: dict[str, str], seen: frozenset[str] = frozenset()) -> set[str]:
    """`name` read down to the properties it conjoins."""
    parts = conjuncts(defs.get(name, ""))
    if parts is None or name in seen:
        return {name}
    return set().union(*(leaves(p, defs, seen | {name}) for p in parts))


def model_of(entry: str) -> str:
    """A check is quint's argv; a tooth leads with its model and a `|`."""
    return entry.split("|")[0] if "|" in entry else entry.split()[1]


def main_of(entry: str, model: str, mods: dict[str, str]) -> str:
    """The module a check verifies, as quint guesses it: `--main=`'s, else the file's only
    module, else the one named after the file."""
    named = re.search(r"--main=(\w+)", entry)
    if named:
        return named.group(1)
    return next(iter(mods)) if len(mods) == 1 else model.removesuffix(".qnt")


def claimed(checks: list[str], sources: dict[str, str]) -> dict[str, set[str]]:
    """The properties each model's registered checks verify. Raises `ValueError` on a check
    whose main module, or a named invariant, the file does not define."""
    found: dict[str, set[str]] = {}
    for entry in checks:
        model = model_of(entry)
        if "--no-invariant" in entry.split():
            continue
        layout(model, sources[model])
        mods = modules(sources[model])
        main = main_of(entry, model, mods)
        if main not in mods:
            raise ValueError(f"{model}: `{entry}` verifies module {main}, which the file lacks")
        scope = reached(model, main, sources)
        defs = {n: b for m in reversed(scope) for n, b in definitions(mods[m]).items()}
        named = [n for group in NAMES.findall(entry) for n in group.split(",")]
        roots = named or [n for m in scope for n in INVARIANT.findall(mods[m])]
        if missing := [r for r in roots if r not in defs]:
            raise ValueError(f"{model}: `{entry}` checks {missing}, which {main} does not define")
        found.setdefault(model, set()).update(*(leaves(r, defs) for r in roots))
    return found


def tooth_names(entry: str) -> list[str]:
    """The invariants a tooth's argument field names: its fourth `|`-separated field alone."""
    fields = entry.split("|")
    arguments = fields[3] if len(fields) > 3 else ""
    return [n for group in NAMES.findall(arguments) for n in group.split(",")]


def mixed(entry: str) -> bool:
    """Whether a tooth's run checks something beside the invariants it names."""
    fields = entry.split("|")
    arguments = (fields[3] if len(fields) > 3 else "").split()
    return "--no-invariant" in arguments or any(a.startswith("--temporal=") for a in arguments)


def toothed(teeth: list[str]) -> dict[str, set[str]]:
    """The invariant each model's teeth require the checker to find violated: a tooth counts for
    the one invariant its run checks alone."""
    found: dict[str, set[str]] = {}
    for entry in teeth:
        if len(names := tooth_names(entry)) == 1 and not mixed(entry):
            found.setdefault(model_of(entry), set()).add(names[0])
    return found


def several(teeth: list[str]) -> list[str]:
    """The teeth that name invariants whose run cannot tell which one broke."""
    refused = []
    for e in teeth:
        names = ", ".join(tooth_names(e))
        if len(tooth_names(e)) > 1:
            refused.append(
                f"{model_of(e)}: a tooth names {names}; a counterexample shows only that one of "
                "them broke, so give each its own tooth"
            )
        elif tooth_names(e) and mixed(e):
            refused.append(
                f"{model_of(e)}: a tooth names {names} beside a temporal property or "
                "`--no-invariant`, so its counterexample need not be the invariant's"
            )
    return refused


def listed(readme: str) -> tuple[dict[tuple[str, str], str], list[str]]:
    """The (model, invariant) rows between the untoothed markers, with their dispositions, and
    what is wrong with the rows: one without a reason or a known disposition, one listed
    twice."""
    lines = readme.split("\n")
    begins = [i for i, line in enumerate(lines) if line == UNTOOTHED]
    ends = [i for i, line in enumerate(lines) if line == UNTOOTHED_END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        raise ValueError(
            "formal/quint/README.md needs one untoothed marker pair, the beginning first"
        )
    rows: dict[tuple[str, str], str] = {}
    wrong = []
    table = [line for line in lines[begins[0] + 1 : ends[0]] if line.strip()]
    for line in table[2:]:  # past the header and its rule
        cells = [c.strip() for c in line.strip().removeprefix("|").removesuffix("|").split("|")]
        model_cell = CELL_MODEL.fullmatch(cells[0]) if cells else None
        name_cell = CELL_NAME.fullmatch(cells[1]) if len(cells) > 1 else None
        if len(cells) != 4 or model_cell is None or name_cell is None:
            wrong.append(f"untoothed list: a row this script cannot read: {line}")
            continue
        model, name = model_cell.group(1), name_cell.group(1)
        disposition, reason = cells[2], cells[3]
        if (model, name) in rows:
            wrong.append(f"{model}: `{name}` is listed twice")
        if not reason.strip():
            wrong.append(f"{model}: `{name}` is listed with no reason")
        if disposition not in DISPOSITIONS:
            wrong.append(f"{model}: `{name}` has disposition {disposition!r}, not debt or settled")
        rows[(model, name)] = disposition
    return rows, wrong


def gaps(
    claims: dict[str, set[str]], teeth: dict[str, set[str]], rows: dict[tuple[str, str], str]
) -> list[str]:
    """What breaks the rule that each claimed invariant is toothed or listed, and not both, and
    that a debt row was debt when the audit began."""
    found = []
    for model in sorted(claims):
        for name in sorted(claims[model]):
            bitten, excused = name in teeth.get(model, set()), (model, name) in rows
            if not bitten and not excused:
                found.append(
                    f"{model}: `{name}` is checked, and no tooth breaks it; add a tooth or list "
                    "it, with its reason, in formal/quint/README.md's untoothed list"
                )
            elif bitten and excused:
                found.append(f"{model}: `{name}` is listed as untoothed, and a tooth breaks it")
    for (model, name), disposition in sorted(rows.items()):
        if name not in claims.get(model, set()):
            found.append(f"{model}: `{name}` is listed as untoothed, and no check verifies it")
        if disposition == "debt" and (model, name) not in AUDIT_DEBT:
            found.append(
                f"{model}: `{name}` is listed as audit debt, which was not debt when the audit "
                "began; give it a tooth or a settled reason"
            )
    return found


def main() -> int:
    checks = [e for r in REGISTRIES for e in registered("FORMAL_CHECKS", r)]
    teeth = [e for r in REGISTRIES for e in registered("FORMAL_TEETH", r)]
    sources = {p.name: p.read_text() for p in QUINT.glob("*.qnt")}
    try:
        rows, wrong = listed(README.read_text())
        claims = claimed(checks, sources)
    except ValueError as refused:
        print(refused, file=sys.stderr)
        return 1
    found = wrong + unreadable(checks, teeth) + several(teeth)
    found += gaps(claims, toothed(teeth), rows)
    for line in found:
        print(line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
