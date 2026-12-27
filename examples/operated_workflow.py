"""A workflow a team operates: it gets a quote, asks a person when the price calls for one, and
orders. The operating commands and pages come with it, and no key or service is needed.

    uv run python examples/operated_workflow.py run start order --store orders.db --key o-1 \
        --params '{"run_id": "o-1", "item": "filter", "count": 12}'
    uv run python examples/operated_workflow.py worker start --store orders.db --until-empty
    uv run python examples/operated_workflow.py serve --store orders.db
"""

import sys
from collections.abc import Mapping
from typing import Any, assert_never

from pydantic import BaseModel, PositiveInt

from effective import (
    Effect,
    MeteredInterpreter,
    Subject,
    append_ledger,
    call_tool,
    compose_key,
    engines,
    story,
)
from effective import config as cfg
from effective.api import claim_ledger
from effective.cli import group
from effective.command import Command
from effective.command import run as run_command
from effective.domain import AskLLM, CallTool
from effective.graph import view
from effective.graph.view import RunGraph
from effective.handlers.durable import GOVERNED, DurableHandler
from effective.markdown import plain
from effective.operating import ApprovalRecord, OutsideView
from effective.operating_api import System
from effective.ops import LedgerRow
from effective.permission import ApprovalPolicy, Governance
from effective.runs import RunStatus
from effective.serving import OPERATING, Operators, serving

# --- the workflow, and who may allow what it does ------------------------------------------


class Order(BaseModel):
    """What a run is started with. Effective keeps entries of its own beside these in a run's
    params, so a task reads its params through a model, which takes only the fields it names."""

    run_id: str
    """The order's own number. Its ledger goes by it, and `run list` shows it."""
    item: str
    count: PositiveInt

    @property
    def terms(self) -> dict[str, Any]:
        """What is ordered, as the ledger, the policy, and the supplier are each told it."""
        return {"item": self.item, "count": self.count}


def ordering(wanted: Order) -> Effect[str]:
    """Order once for each order number: the first run to claim it says what is ordered, so a
    second run with other terms fails before anyone is asked to allow it."""
    yield from claimed(wanted)
    price = yield from priced(wanted)
    yield from allowed(wanted, price)
    return (yield from placed(wanted))


@story.step(
    "Take the order number",
    reason="A number is good for one order, however often it is sent",
    outcome=lambda _held, wanted: story.Outcome(
        t"{wanted.run_id} is for {wanted.count} of {wanted.item}", standing="confirmed"
    ),
)
def claimed(wanted: Order) -> Effect[None]:
    event_id = compose_key(t"requested:{Subject(wanted.run_id)}")
    held = yield from claim_ledger(LedgerRow(event_id=event_id, kind="requested", **wanted.terms))
    if {name: held[name] for name in wanted.terms} != wanted.terms:
        raise ValueError(plain(t"order {wanted.run_id} is already for {held['item']}"))


@story.step(
    "Ask the supplier's price",
    reason="The price decides who may allow the order",
    outcome=lambda price, wanted: story.Outcome(
        t"${price} for {wanted.count} of {wanted.item}", standing="claimed"
    ),
)
def priced(wanted: Order) -> Effect[int]:
    return (yield from call_tool("quote", wanted.terms, int))


@story.step("Get the order allowed", reason="A person answers for what is spent")
def allowed(wanted: Order, price: int) -> Effect[None]:
    """The policy `BUYING` holds this row until a person approves it."""
    event_id = compose_key(t"supply:{Subject(wanted.run_id)}")
    row = {"price": price, "proposed_by": "supplies", **wanted.terms}
    yield from append_ledger(LedgerRow(event_id=event_id, kind="order", **row))


@story.step(
    "Place the order",
    reason="What was allowed is what is bought",
    outcome=lambda answer, _wanted: story.Outcome(
        t"The supplier says: {answer}", standing="confirmed"
    ),
)
def placed(wanted: Order) -> Effect[str]:
    return (yield from call_tool("place", {"order": wanted.run_id, **wanted.terms}, str))


BUYING = Governance(
    gate="supplies",
    policies=(
        ApprovalPolicy(
            policy="approve-order",
            row="order",
            prompt="place this order?",
            measure="price",
            approvers={"lead": 5000},
            terms=("item", "price"),
        ),
    ),
)


def world(op: CallTool[Any]) -> Any:
    """The supplier. A real system calls its API here."""
    return 40 * op.args["count"] if op.name == "quote" else plain(t"placed {op.args['order']}")


def no_model(op: AskLLM[Any]) -> Any:
    raise TypeError("an order asks no model")


def register(engine: Any) -> None:
    """Each workflow by name, on either engine. The commands and the server both call this."""

    @engine.register_task("order", governance=BUYING)
    def order(params: dict[str, Any], ctx: Any) -> str:
        wanted = Order.model_validate(params)
        with engines.ledger(engine, wanted.run_id) as ledger:
            handler = DurableHandler(
                ctx, MeteredInterpreter(llm=no_model, tools=world), ledger=ledger
            )
            return handler.run(lambda: ordering(wanted))


# --- what the operating pages need from the system -----------------------------------------


def described(asked: ApprovalRecord | RunStatus) -> str | None:
    """An approval or a run in the words of the people who order supplies, or `None` for one this
    system did not write."""
    match asked:
        case RunStatus(task_name="order", params={"item": item, "count": count}):
            return plain(t"order {count} of {item}")
        case RunStatus():
            return None
        case ApprovalRecord(detail=[{"item": item, "price": price}, *_]):
            return plain(t"spend ${price} on {item}")
        case ApprovalRecord():
            return None
        case unreachable:
            assert_never(unreachable)


PHASES: Mapping[str, str] = {"tool:quote": "price it", "tool:place": "place the order"}


def phase(key: str) -> str:
    """The phase a recorded step belongs to, by the step's key."""
    if key == GOVERNED.display() or "ledger;requested:" in key:
        return "price it"
    if "ledger;supply:" in key:
        return "get it allowed"
    for step, named in PHASES.items():
        if key.endswith(step):
            return named
    raise OutsideView("these are not an order's steps")


def phases(graph: RunGraph) -> RunGraph:
    return view.phased(graph, phase)


VIEWS = {"phases": phases}

SUPPLIES = System(describe=described, views=VIEWS)
"""The supplies system, as its command line and its pages mount it."""


# --- the command line, the server, and who operates them -----------------------------------


class Deployment(BaseModel):
    operating: Operators


PEOPLE = [{"name": "lead", "roles": ["approver"]}, {"name": "ops", "roles": ["operator"]}]


def operators() -> Operators:
    """Who may do what, on this machine. A deployment sets it in a YAML file."""
    deployed = cfg.over(OPERATING, cfg.given("operating.people", PEOPLE), layer="this machine")
    return cfg.resolve(deployed, Deployment).operating


def program() -> Command:
    return group(
        "supplies",
        **SUPPLIES.commands(register),
        serve=serving(register, operators, system=SUPPLIES),
    )


if __name__ == "__main__":
    sys.exit(run_command(program(), sys.argv[1:]))
