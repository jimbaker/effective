"""`firm`: the agent firm's command line. One command of the firm's own writes a case as a request
to run it, and effective's operating commands (`effective.nouns`) and server
(`effective.serving`) start, work, approve, and show its runs. `resolve.sh` takes a case through
them.

`case request`, the worker, and `serve` stand the firm up from the deployment `FIRM_CONFIG` names
(`examples.agentfirm.deployment`): the books the firm keeps, its approvers, its telemetry, and who
operates it. A run started by one process is worked, approved, and finished by any other that
names the same store and deployment.
"""

import sys
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import uuid4

from fastapi import FastAPI

from effective import config as cfg
from effective import engines, operating
from effective.cli import configurable, group
from effective.command import Command, Refusal
from effective.command import run as run_command
from effective.config.carried import carried
from effective.operating import RunRequestRecord
from effective.operating_api import System
from effective.serving import hosted as hosting
from effective.serving import serving
from effective.telemetry import SpanSource

from .cases import CASES, Requests, case
from .deployment import (
    CODE,
    MAIN,
    Deployment,
    OtherBooks,
    check_store,
    deployment,
    deployment_config,
    described,
    hold_store,
    production,
    registration,
    settled_as,
)
from .erp.odoo import CaseRefused
from .erp.port import Unknown
from .invoices import invoice
from .manifest import Manifest, head
from .pages import PAGES
from .phases import VIEWS


def requested(
    store: str,
    case: str,
    config: cfg.Config,
    *,
    queue: str = "default",
) -> RunRequestRecord:
    """The request to resolve `case`, as the deployment `config` sets the firm up, at the head of
    the knowledge `store` keeps, once the deployment's books hold the case. Its params carry the
    deployment (`effective.config.carried`), so `run show` reports its digest, as the run's
    manifest records it."""
    deployed = cfg.resolve(config, Deployment)
    with (
        operating.opened(store, queue, create=True) as engine,
        engines.ledger(engine, None) as kept,
    ):
        check_store(engine, deployed.books)
        deployed.books.open(CASES[case], deployed.credentials)
        hold_store(engine, deployed.books)  # now, so an address mistyped above holds no store
        pinned = head(kept.read, MAIN)
    run_id = str(uuid4())
    manifest = Manifest(
        case=CASES[case],
        books=MAIN,
        critic=deployed.critic,
        knowledge=pinned,
        code=CODE,
        models={"proposer": "scripted", "critic": "scripted"},
        budget=None if deployed.budget is None else Decimal(str(deployed.budget)),
        config=cfg.digest(config),
        settlement=settled_as(run_id),
    )
    return RunRequestRecord(
        workflow="resolve", params=carried(manifest.params(), config), key=run_id
    )


@dataclass(frozen=True)
class Firm:
    """The firm as a deployment sets it up, from the config `FIRM_CONFIG` names: what requests
    its cases (`cases.Requests`)."""

    config: cfg.Config

    def requested(self, store: str, case: str, *, queue: str) -> RunRequestRecord | Refusal:
        try:
            return requested(store, case, self.config, queue=queue)
        except (LookupError, Unknown, CaseRefused) as refused:
            return Refusal(t"the books could not be opened: {refused}")
        except OtherBooks:
            return Refusal(
                "the store serves a deployment with other books than this one's: name its "
                "deployment in FIRM_CONFIG"
            )


FIRM = System(
    nouns=(case, invoice),
    provides={Requests: lambda: Firm(deployment_config())},
    describe=described,
    views=VIEWS,
    pages=PAGES,
)
"""The firm, as each surface mounts it: its runs and approvals in its terms, its views of a run,
and its pages."""


def _spans() -> SpanSource:
    """The deployment's spans, which `run graph` and the served pages measure a run by."""
    return deployment().telemetry.source()


def program() -> Command:
    """The `firm` command line."""
    return configurable(
        group(
            "firm",
            **FIRM.commands(production, spans=_spans),
            serve=serving(production, lambda: deployment().operating, spans=_spans, system=FIRM),
        )
    )


def hosted() -> FastAPI:
    """The firm's operating server for a host to run for others, as `uvicorn --factory` takes it,
    from the deployment `FIRM_CONFIG` names (`effective.serving.hosted`). It reads the deployment
    once, when the factory runs, and registers the firm's tasks and requests its cases as that
    reading sets them, so a change to the deployment takes effect when the server starts
    again."""
    config = deployment_config()
    settled = cfg.resolve(config, Deployment)
    return hosting(
        registration(settled),
        settled.operating,
        spans=settled.telemetry.source(),
        system=replace(FIRM, provides={Requests: lambda: Firm(config)}),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """The `firm` command line."""
    try:
        return run_command(program(), sys.argv[1:] if argv is None else argv)
    except OtherBooks as refused:
        said = Refusal(t"{refused}")
    return run_command(lambda _argv: said, [])


__all__ = ["hosted", "main", "program", "requested"]
