"""What a research run prints: its settled cells as a table, and what its spans say it spent."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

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


def spent(spans: Sequence[Mapping[str, Any]]) -> float:
    """The dollars a run's spans report. A `claude -p` read that failed once it reported its usage
    counts, since its error span carries the bill."""
    return sum(tally.cost for tally in tallies(spans).values())


def summary(spans: Sequence[Mapping[str, Any]], budget: float, charged: float = 0.0) -> Markdown:
    """What a run's spans say it spent of its `budget` and took, from its first op to its last, and
    a markdown table of its ops. `charged` is what its sources beside the web were paid, which no
    span carries."""
    head = ["op", "asked", "from cache", "input tokens", "output tokens", "cost", "seconds"]
    rows = [
        [op, o.asked, o.cached, o.tokens_in, o.tokens_out, t"{o.cost:.4f}", t"{o.seconds:.1f}"]
        for op, o in tallies(spans).items()
    ]
    started = min((span["startTimeUnixNano"] for span in spans), default=0)
    seconds = (max((span["endTimeUnixNano"] for span in spans), default=0) - started) / 1e9
    sources = t", ${charged:.2f} of it for records," if charged else ""
    total = spent(spans) + charged
    said = t"Spent ${total:.4f} of ${budget:.2f}{sources} in {seconds:.1f} seconds."
    return markdown(t"{said}\n\n{table(head, rows)}")
