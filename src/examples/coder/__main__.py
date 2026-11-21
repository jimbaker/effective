"""Run the coder on a project directory.

    python -m examples.coder PROJECT "fix the failing test" [--model M] [--budget USD] [--write]
        [--skills PACK --skill NAME ...]

The directory's text files are copied in; the run works on the copy in a durable SQLite store at
`PROJECT/.coder/runs.db`, with spans beside it. A gate refuses every op once the run's measured
cost reaches `--budget`. Each `--skill` is activated once from the pack at `--skills` and
rendered into every visit. It prints how the run stopped, its cost, and a diff of what it
committed. `--write` copies the committed files back into PROJECT. `OPENAI_API_KEY` is read from
the environment.
"""

import difflib
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import openai
from pydantic import BaseModel, ConfigDict, Field

from effective import config as cfg
from effective.budget import MeasuredBudget
from effective.budget import as_policy as budget_policy
from effective.checkpoints import read_sqlite_conn
from effective.cli import command as configured_command
from effective.coding.tier import tree_paths
from effective.combinators import hoisted
from effective.command import Refusal, run
from effective.cost import MeteredInterpreter
from effective.engines.sqlite import SqliteApp, SqliteLedger, TaskSnapshot
from effective.govern import govern
from effective.handlers.durable import DurableHandler
from effective.interpreters.openai import ResponsesTurnCaller, profile_for
from effective.interpreters.tool_catalog import strict_function_tools
from effective.keys.grammar import parse
from effective.machine.trampoline import changed_paths
from effective.skills import SkillRegistry
from effective.telemetry import otlp_jsonl_sink, render_message, traced
from examples.coder.machine import coder
from examples.coder.prompt import system_prompt
from examples.coder.tools import TOOLS, serving, text

TEXT_SUFFIXES = frozenset({".py", ".txt", ".md", ".cfg", ".toml", ".ini", ".json", ".rst"})
MAX_FILE_BYTES = 64_000


def copy_in(root: Path) -> dict[str, str]:
    """The project's text files by relative path, skipping dot-paths, large files and bytes that
    are not UTF-8.

    A symlink is skipped whatever it points at, and every file has to resolve to somewhere under
    the project. Otherwise the copy is where isolation is lost: a link in the directory reads a
    host file into the tree, and the container the tools run in never sees it, because the file is
    already in the prompt."""
    inside = root.resolve()
    tree: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink() or not path.is_file():
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if not path.resolve().is_relative_to(inside):
            continue
        if path.suffix not in TEXT_SUFFIXES or path.stat().st_size > MAX_FILE_BYTES:
            continue
        try:
            tree[relative.as_posix()] = path.read_text()
        except UnicodeDecodeError:
            continue
    tree_paths(tree)
    return tree


def next_run_id(app: SqliteApp) -> str:
    """The run's name: its ordinal in this store. Every key it enters says what it names, as in
    `machine:3`."""
    (count,) = app.conn.execute("SELECT COUNT(*) FROM tasks").fetchone()
    return str(count + 1)


def committed_tree(app: SqliteApp, task_id: Any) -> dict[str, str]:
    """The tree the postamble stored: the run's one artifact checkpoint."""
    for checkpoint in read_sqlite_conn(app.conn, task_id, exclude=()):
        if parse(checkpoint.key.stored()).terms[0].tag == "artifact":
            return dict(checkpoint.state)
    raise LookupError("the run committed no artifact")


def diff(before: Mapping[str, str], after: Mapping[str, str]) -> str:
    """A unified diff of every changed path, with `/dev/null` for the side a path is absent from,
    so a file created or removed empty still shows its header."""
    return "".join(_file_diff(before, after, path) for path in changed_paths(before, after))


def _header(side: str, path: str) -> str:
    """A header's file name. A path holding a control character, a quote or a backslash is written
    as a JSON string, so a newline in a model-chosen path cannot start a second header."""
    name = side + path
    if any(ord(c) < 0x20 or c in '"\\' for c in path):
        return json.dumps(name, ensure_ascii=False)
    return name


def _file_diff(before: Mapping[str, str], after: Mapping[str, str], path: str) -> str:
    old = _header("a/", path) if path in before else "/dev/null"
    new = _header("b/", path) if path in after else "/dev/null"
    lines = difflib.unified_diff(
        before.get(path, "").splitlines(keepends=True),
        after.get(path, "").splitlines(keepends=True),
        old,
        new,
    )
    return "".join(lines) or text(t"--- {old}\n+++ {new}\n")


class Coding(BaseModel):
    """Code toward a goal in a copy of a project, and print the diff the run commits. The model is
    OpenAI's, with `OPENAI_API_KEY`."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    project: str
    """The project to work in; it is copied, and changed only with `--write`."""
    goal: str
    """What the code should do when the run ends."""
    model: str
    """The OpenAI model that codes."""
    budget: float = Field(ge=0)
    """The run's budget in dollars for its model calls: a finite amount, zero or more."""
    visits: int
    """Visits to the project, each a fresh conversation."""
    turns: int
    """Turns per visit."""
    write: bool
    """Copy the committed files back into the project."""
    skills: str | None
    """A skill pack: one `SKILL.md` per directory."""
    skill: list[str]
    """A skill from the pack, `--skill NAME` once for each; needs `--skills`."""


CODING = cfg.union(
    cfg.declare("project", cfg.STR),
    cfg.declare("goal", cfg.STR),
    cfg.given("model", "gpt-5.6-luna"),
    cfg.given("budget", 0.05),
    cfg.given("visits", 3),
    cfg.given("turns", 12),
    cfg.given("write", False),
    cfg.given("skills", None, cfg.optional(cfg.STR)),
    cfg.given("skill", [], cfg.list_of(cfg.STR)),
)
"""A coder run's settings, with their defaults; the project and the goal are the command line's."""


def coding(asked: Coding) -> int | Refusal:
    """Run the coder as `asked`, unless it names a skill with no pack to find it in."""
    if asked.skill and asked.skills is None:
        return Refusal(t"--skill names a skill in the pack --skills gives")
    pack = (
        SkillRegistry.in_memory({}) if asked.skills is None else SkillRegistry.load(asked.skills)
    )

    seed = copy_in(Path(asked.project))
    store = Path(asked.project) / ".coder"
    store.mkdir(exist_ok=True)
    app = SqliteApp(str(store / "runs.db"))
    try:
        return run_in(app, asked, seed, store, pack)
    finally:
        app.close()


def run_in(
    app: SqliteApp,
    asked: Coding,
    seed: Mapping[str, str],
    store: Path,
    pack: SkillRegistry,
) -> int:
    """Run the coder once in `app`'s store, report how it stopped, and write back on `--write`."""
    run_id = next_run_id(app)
    profile = profile_for(asked.model)
    caller = ResponsesTurnCaller(
        client=openai.OpenAI(),
        system_prompt=system_prompt(),
        model=asked.model,
        price=profile.price,
        extra={"reasoning_effort": profile.reasoning_effort},
        tools=strict_function_tools(TOOLS),
    )
    interpreter = MeteredInterpreter(
        llm=caller,
        tools=serving(pack),
        domain_layers=[traced(otlp_jsonl_sink(store / "spans.jsonl"), session_id=run_id)],
    )

    @app.register_task("coder")
    def task(params: dict[str, Any], ctx: Any) -> Any:
        ledger = SqliteLedger(app.conn, params["run_id"], app.write_lock)
        spend = MeasuredBudget(run_id=params["run_id"], overall=asked.budget, on_exhaust="fail")
        gate = govern(budget_policy(spend), gate="spend", run_id=params["run_id"])
        handler = DurableHandler(
            ctx,
            interpreter,
            ledger=ledger,
            op_layers=(gate,),
        )
        return handler.run(
            lambda: hoisted(
                asked.skill,
                lambda pins: coder(
                    params["run_id"],
                    params["goal"],
                    params["tree"],
                    visits=asked.visits,
                    turns=asked.turns,
                    pins=pins,
                ),
            )
        )

    params = {"run_id": run_id, "goal": asked.goal, "tree": seed}
    task_id = app.spawn("coder", params)
    snapshot = app.run_until_result(task_id)
    cost = interpreter.meter.cost
    match snapshot:
        case None:
            print(render_message(t"{run_id}: parked ${cost:.4f}"), file=sys.stderr)
            return 1
        case TaskSnapshot(state="completed"):
            pass
        case TaskSnapshot(state=state, failure=failure):
            print(render_message(t"{run_id}: {state} ${cost:.4f} {failure}"), file=sys.stderr)
            return 1
    result = snapshot.result
    print(render_message(t"{run_id}: {result} ${cost:.4f}"))
    tree = committed_tree(app, task_id)
    print(diff(seed, tree), end="")
    if asked.write:
        for path, content in tree.items():
            if seed.get(path) != content:
                (Path(asked.project) / path).parent.mkdir(parents=True, exist_ok=True)
                (Path(asked.project) / path).write_text(content)
    return 0 if result["passed"] else 1


command = configured_command(
    CODING,
    Coding,
    coding,
    name="python -m examples.coder",
    positional=("project", "goal"),
    usage="Usage: python -m examples.coder PROJECT GOAL [OPTIONS]",
)
"""The command `python -m examples.coder PROJECT GOAL [FLAG...]`."""


def main(argv: list[str] | None = None) -> int:
    return run(command, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
