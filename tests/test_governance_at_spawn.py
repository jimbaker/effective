"""A run's governance is fixed when it is spawned, from the registration of the process that
spawns it, so the worker that claims it later cannot change it; on both engines."""

from pathlib import Path

import pytest
from _office import OFFICE, ledger_of, office_store, work, writes_off

from effective import operating
from effective.cost import MeteredInterpreter, Usage
from effective.engines import open
from effective.handlers.durable import DurableHandler
from effective.permission import UNPINNED, Governance, Unpinned


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def registered(
    engine, *, declared=UNPINNED, built: Governance | Unpinned | None = UNPINNED
) -> None:
    """Register the write-off on `engine`, declaring `declared` for its runs' governance, with a
    body that builds `built` for a run spawned without a pin, or takes the declaration's."""

    @engine.register_task("write-off", governance=declared)
    def written_off(params, ctx):
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran"),
            ledger=ledger_of(engine, params["run_id"]),
            governance=built,
        ).run(lambda: writes_off(params["run_id"], params.get("amount", 500)))


def _state(
    spawner, url: str, queue: str, *, declared, built, amount: int = 500, works=UNPINNED
) -> str:
    """The state a write-off spawned by `spawner` under `declared` reaches once a worker whose
    registration declares `works` and whose body builds `built` works it."""
    registered(spawner, declared=declared)
    spawner.spawn("write-off", {"run_id": "r-1", "amount": amount})
    worker = open(url, queue=queue)
    try:
        registered(worker, declared=works, built=built)
        work(worker)
    finally:
        worker.close()
    (run,) = operating.runs(url, queue=queue)
    return run.state


CASES = {
    "pinned at spawn": (OFFICE, None, 500, "waiting"),
    "pinned empty at spawn": (None, OFFICE, 500, "completed"),
    "unpinned, left to the worker": (UNPINNED, OFFICE, 500, "waiting"),
    "a function of params, over its gate": (
        lambda params: OFFICE if params["amount"] > 100 else None,
        None,
        500,
        "waiting",
    ),
    "a function of params, under its gate": (
        lambda params: OFFICE if params["amount"] > 100 else None,
        OFFICE,
        50,
        "completed",
    ),
}


@pytest.mark.parametrize(("declared", "built", "amount", "state"), CASES.values(), ids=CASES)
def test_a_run_is_governed_as_its_spawn_pinned_it_whichever_worker_claims_it(
    store, declared, built, amount, state
):
    engine, url, queue = store
    assert _state(engine, url, queue, declared=declared, built=built, amount=amount) == state


def test_a_pin_its_parent_set_is_kept_over_the_registration_s(store):
    engine, url, queue = store
    registered(engine, declared=None)
    pinned = OFFICE.model_dump(mode="json")
    engine.spawn("write-off", {"run_id": "r-1", "__governed_by__": pinned})
    work(engine)
    (run,) = operating.runs(url, queue=queue)
    assert run.state == "waiting"


SHOWN = {
    "a value": (OFFICE, OFFICE, "value"),
    "none": (None, None, "value"),
    "a function of params": (lambda params: OFFICE, None, "params"),
    "nothing": (UNPINNED, None, None),
}


@pytest.mark.parametrize(("declared", "governance", "pinned_by"), SHOWN.values(), ids=SHOWN)
def test_workflow_show_says_how_a_spawn_governs_its_runs(declared, governance, pinned_by):
    (shown,) = operating.workflows(lambda engine: registered(engine, declared=declared))
    assert (shown.governance, shown.pinned_by) == (governance, pinned_by)


@pytest.mark.parametrize(("works", "state"), [(OFFICE, "waiting"), (None, "completed")])
def test_a_run_spawned_unpinned_is_governed_by_its_worker_s_declaration(store, works, state):
    engine, url, queue = store
    assert _state(engine, url, queue, declared=UNPINNED, built=UNPINNED, works=works) == state


def test_a_spawn_its_key_already_names_resolves_no_governance(store):
    engine, _, _ = store
    registered(engine, declared=lambda params: OFFICE if params["amount"] > 100 else None)
    first = engine.spawn("write-off", {"run_id": "r-1", "amount": 500}, idempotency_key="one")
    assert engine.spawn("write-off", {}, idempotency_key="one") == first


def test_a_registration_made_again_unpinned_pins_nothing(store):
    engine, url, queue = store
    registered(engine, declared=OFFICE)
    assert _state(engine, url, queue, declared=UNPINNED, built=None) == "completed"


def _unreadable(params):
    """A declaration that reads a field no run here holds."""
    return OFFICE if params["new_config"] else None


@pytest.mark.parametrize(("pinned", "state"), [(None, "completed"), (OFFICE, "waiting")])
def test_a_pinned_run_never_resolves_its_worker_s_declaration(store, pinned, state):
    engine, url, queue = store
    registered(engine, declared=pinned)
    assert _state(engine, url, queue, declared=pinned, built=UNPINNED, works=_unreadable) == state
