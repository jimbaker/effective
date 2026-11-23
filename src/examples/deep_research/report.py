"""What a research run prints, its settled cells as a table and its telemetry's summary, and the
record it keeps of itself."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, assert_never

from effective.keys import Key
from effective.markdown import Markdown, markdown, table
from examples.deep_research.research import Stop

STOPS: dict[Stop, str] = {
    "settled": "Stopped: every cell is settled.",
    "steps": "Stopped: the steps ran out.",
    "leads": "Stopped: no lead was left to act on.",
    "budget": "Stopped: the dollar budget or a service's cap refused a request.",
}
"""What a printed report says of why its run stopped."""


def answers(report: Mapping[str, Any]) -> Markdown:
    """A markdown table of each cell's value and the pages that state it."""
    rows = [
        [cell, found["value"], ", ".join(found["sources"])] if found else [cell, "unsettled", ""]
        for cell, found in report.items()
    ]
    return table(["cell", "value", "sources"], rows)


@dataclass
class Tally:
    """One op's spans in a run: how many, how many were answered from what was kept, tokens,
    cost and seconds."""

    asked: int = 0
    cached: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost: float = 0.0
    seconds: float = 0.0


def tallies(spans: Sequence[Mapping[str, Any]]) -> dict[str, Tally]:
    """One run's spans tallied by op, the last term of each span's placed key."""
    by_op: dict[str, Tally] = {}
    for span in spans:
        attributes = span.get("attributes", {})
        if (stored := attributes.get("effective.key")) is None:
            continue
        tally = by_op.setdefault(Key.parse(stored).terms()[-1].render(), Tally())
        tally.asked += 1
        tally.cached += bool(attributes.get("effective.reused"))
        tally.tokens_in += attributes.get("gen_ai.usage.input_tokens", 0)
        tally.tokens_out += attributes.get("gen_ai.usage.output_tokens", 0)
        tally.cost += attributes.get("effective.cost.usd", 0.0)
        tally.seconds += (span["endTimeUnixNano"] - span["startTimeUnixNano"]) / 1e9
    return dict(sorted(by_op.items()))


def summary(run: Mapping[str, Any]) -> Markdown:
    """What `run`'s record says it spent and took, and a markdown table of its ops."""
    head = ["op", "asked", "from cache", "input tokens", "output tokens", "cost", "seconds"]
    counted = ("asked", "cached", "tokens_in", "tokens_out")
    rows = [
        [op, *(o[k] for k in counted), t"{o['cost']:.4f}", t"{o['seconds']:.1f}"]
        for op, o in run["ops"].items()
    ]
    cost, budget, seconds = run["cost"], run["budget"], run["seconds"]
    spent = t"Spent ${cost:.4f} of ${budget:.2f} in {seconds:.1f} seconds."
    return markdown(t"{spent}\n\n{table(head, rows)}")


RECORDS = "records"
RECORD = "record.json"
"""Each run's record is `RECORDS/RUN_ID/RECORD` in the run's directory."""
PARTIAL = "record.json.partial"
"""A record being written, renamed to `RECORD` once whole, so a record reads back whole or not
at all."""


def record(
    run_id: str,
    task: str,
    settings: Mapping[str, Any],
    ended: Mapping[str, Any] | str,
    spans: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The record of the run `run_id`, queued under `task` with `settings`, which hold its
    `cells` and its `budget`, and which `ended` with its report, or with the reason it
    did not complete: its task and settings; why it stopped, or `failed`; how many of its cells
    settled, or `None` when it failed, since a failed task keeps no report; the cost on its
    spans, every attempt's, against its `budget`; the seconds from its first op to its last; and
    its spans tallied by op; and which budget refused it, when one stopped it, or `None`. A
    `claude -p` read that failed once it reported its usage counts,
    since its error span carries the bill."""
    match ended:
        case str() as reason:
            outcome: dict[str, Any] = {
                "stopped": "failed",
                "failure": reason,
                "settled": None,
                "refused": None,
            }
        case Mapping() as report:
            settled = sum(bool(found) for found in report["cells"].values())
            outcome = {
                "stopped": report["stopped"],
                "settled": settled,
                "refused": report.get("refused"),
            }
        case unreachable:
            assert_never(unreachable)
    by_op = tallies(spans)
    timed = [(s["startTimeUnixNano"], s["endTimeUnixNano"]) for s in spans]
    return {
        "run": run_id,
        "task": task,
        "settings": dict(settings),
        **outcome,
        "cells": len(settings["cells"]),
        "cost": sum(tally.cost for tally in by_op.values()),
        "budget": settings["budget"],
        "seconds": (max(e for _, e in timed) - min(s for s, _ in timed)) / 1e9 if timed else 0.0,
        "ops": {op: asdict(tally) for op, tally in by_op.items()},
    }


def kept(root: Path, run: Mapping[str, Any]) -> Path:
    """Keep `run`'s record in `root`, and return where."""
    (path := _named(root, run["run"])).parent.mkdir(parents=True, exist_ok=True)
    (partial := path.with_name(PARTIAL)).write_text(json.dumps(run, indent=2))
    partial.replace(path)
    return path


def kept_record(root: Path, run_id: str) -> dict[str, Any]:
    """The record the run `run_id` kept in `root`."""
    return json.loads(_named(root, run_id).read_text())


def recorded(root: Path, run_id: str) -> Markdown:
    """What the run `run_id`'s record in `root` says it spent and took, or that it kept none."""
    try:
        return summary(kept_record(root, run_id))
    except OSError, ValueError:
        return markdown(t"No record of this run reads back from {str(root / RECORDS):code}.")


def _named(root: Path, run_id: str) -> Path:
    return root / RECORDS / run_id / RECORD
