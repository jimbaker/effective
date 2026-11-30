"""The Quint declaration index: every name a document may cite from a model, as Quint parsed it.

`scripts/link_check.py` checks a citation such as `` `budget_confluence.qnt`: `sharedMeter` ``
against `formal/quint/declarations.txt`, one `<model> <name>` per line. This script writes that
file from `quint parse`'s IR and source map. Declaration nodes (`var`, `const`, `val`, `def`,
`action`, `temporal`, `type`, `assume`, `run`, local definitions included), the record fields and
sum variants of a type, and the field names of a record literal (a design toggle such as
`takeBack`) contribute names. String values contribute none, and a comment is not in the IR. A
name counts for the file its node comes from, by the source map, so a model that imports
another is credited only with what it declares itself.

Usage:
    uv run python scripts/quint_index.py             # print the index, quint in its container
    uv run python scripts/quint_index.py --host      # the same with the pinned host quint
    uv run python scripts/quint_index.py --write F   # replace F with the index, once it is built

With `--write` the file is replaced only by a built index: a parse that fails, or one that
declares nothing, leaves the file as it was, where a shell's `>` would have emptied it first.
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
MODELS = REPO / "formal" / "quint"
IMAGE = "effective-formal:0.34.0-0.62.4"  # the image scripts/formal_quint_container.sh runs
HOST_QUINT = REPO / "infra" / "formal" / "node_modules" / ".bin" / "quint"
# Parse each model into a temporary directory of this run's own, and print one JSON line per
# model: its file name, its IR and its source map.
PARSE_ALL = r"""set -e
t=$(mktemp -d)
for f in *.qnt; do
  "$QUINT" parse "$f" --out "$t/ir.json" --source-map "$t/map.json" >/dev/null
  node -e 'const fs = require("fs"); const [file, ir, map] = process.argv.slice(1);
    console.log(JSON.stringify({file, ir: JSON.parse(fs.readFileSync(ir)),
      map: JSON.parse(fs.readFileSync(map))}))' "$f" "$t/ir.json" "$t/map.json"
done
rm -rf "$t"
"""
DECLARATION_KINDS = {"var", "const", "def", "typedef", "assume"}


def parse_all(host: bool) -> list[dict]:
    """Each model's `{file, ir, map}`, from one run of `quint parse` over every model."""
    if host:
        env = {**os.environ, "QUINT": str(HOST_QUINT)}
        cmd = ["bash", "-c", PARSE_ALL]
        run = subprocess.run(cmd, cwd=MODELS, env=env, capture_output=True, text=True, check=True)
    else:
        cmd = [
            "podman", "run", "--rm", "--network=none",
            "-v", f"{MODELS}:/spec:ro,Z", "--entrypoint", "sh", IMAGE,
            "-c", "cd /spec && export QUINT=quint && " + PARSE_ALL,
        ]  # fmt: skip
        run = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return [json.loads(line) for line in run.stdout.splitlines() if line.strip()]


class OwnSource:
    """Whether an IR node id comes from the model being indexed, by its source map."""

    def __init__(self, file: str, source_map: dict) -> None:
        self._own = {k for k, path in source_map["sourceIndex"].items() if Path(path).name == file}
        self._map = source_map["map"]

    def __call__(self, node_id: int) -> bool:
        entry = self._map.get(str(node_id))
        return entry is not None and str(entry[0]) in self._own


def declared(node: dict) -> Iterator[str]:
    """The names one IR node declares: a declaration's, a record field's, a record literal's keys.

    A type variable is a `var` node too, inside a type and with no type of its own, so a `var`
    declares a name only when it carries a type, as a state variable does.
    """
    kind, name = node.get("kind"), node.get("name")
    typed = kind != "var" or "typeAnnotation" in node
    if kind in DECLARATION_KINDS and isinstance(name, str) and typed:
        yield name
    if isinstance(node.get("fieldName"), str):
        yield node["fieldName"]
    if kind == "app" and node.get("opcode") == "Rec":
        yield from (a["value"] for a in node["args"][::2] if a.get("kind") == "str")


def names(node: object, own: OwnSource, owned: bool = False) -> Iterator[str]:
    """Every name the IR below `node` declares in the model `own` stands for.

    A node with an id comes from the file the source map gives it; a node without one (a record
    field, a sum variant) comes from its parent's.
    """
    if isinstance(node, list):
        for item in node:
            yield from names(item, own, owned)
        return
    if not isinstance(node, dict):
        return
    if "id" in node:
        owned = own(node["id"])
    if owned:
        yield from declared(node)
    for value in node.values():
        yield from names(value, own, owned)


def index(parsed: list[dict]) -> list[str]:
    """The index's lines: `<model> <name>`, sorted, each once."""
    lines = set()
    for p in parsed:
        own = OwnSource(p["file"], p["map"])
        lines |= {f"{p['file']} {name}" for name in names(p["ir"]["modules"], own)}
    return sorted(lines)


def write(path: Path, lines: list[str]) -> None:
    """Replace `path` with `lines`, through a temporary file of this call's own beside it, so a
    reader, or a second writer, never sees a part of either."""
    fd, part = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as out:
            out.write("".join(f"{line}\n" for line in lines))
        Path(part).replace(path)
    except BaseException:
        Path(part).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the Quint declaration index.")
    parser.add_argument("--host", action="store_true", help="run the pinned host quint")
    parser.add_argument("--write", type=Path, metavar="FILE", help="replace FILE with the index")
    args = parser.parse_args(argv)
    if args.host and not HOST_QUINT.exists():
        print("no pinned quint: run 'just formal-setup' first", file=sys.stderr)
        return 1
    try:
        parsed = parse_all(args.host)
    except subprocess.CalledProcessError as failed:
        print(failed.stderr, file=sys.stderr)
        print("quint parse failed: the index is left as it was", file=sys.stderr)
        return 1
    lines = index(parsed)
    if args.write is None:
        for line in lines:
            print(line)
        return 0
    if not lines:
        print(f"the index declares nothing: {args.write} is left as it was", file=sys.stderr)
        return 1
    write(args.write, lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
