"""Deep research deployed: what answers its runs, the directory it keeps them in, and who operates
them.

The deployment is the YAML files `RESEARCH_CONFIG` names, separated by `:` and layered in order
over `DEPLOYMENT`, or `deploy/local.yaml` when it names none:

| name        | what it sets                                                                  |
|-------------|-------------------------------------------------------------------------------|
| `world`     | what answers a run: `live`, the open web and the models that read it, or      |
|             | `kestrel`, a fictional web answered from tables (`kestrel.py`)                |
| `dir`       | the directory that keeps the store (`runs.db`), the services' caps, the kept  |
|             | answers, and the spans                                                        |
| `search`    | the search API: `tavily` or `brave`                                           |
| `held`      | answer searches only from those kept in `dir`, and send none                  |
| `searches`  | the search requests `dir` may send, over every run                            |
| `tokens`    | the tokens each service may spend in `dir`, over every run                    |
| `model`     | the `claude -p` model that reads each page                                    |
| `reconcile` | the OpenAI model that judges each claim's quote and groups spellings, or      |
|             | `null` for the quote check alone                                              |
| `sources`   | what a run may ask beside the web, by name; Kestrel's are `kestrel.SOURCES`   |
| `keys`      | each service's key, a `SecretRef` resolved through `operating.stores`         |
| `operating` | the people who operate it, and what each role may do                          |

A run keeps what it was asked, and the deployment that works it answers it. `production` registers
the workflow as the deployment sets it, for effective's operating commands (`effective.operating`)
and its server (`effective.serving`).
"""

import os
from collections.abc import Mapping
from functools import cached_property
from pathlib import Path
from typing import Any, Literal, Self, assert_never

from openai import OpenAI
from pydantic import BaseModel, ConfigDict, model_validator
from typesafe_sdk import TypeSafeClient

from effective import config as cfg
from effective import engines
from effective.cache import Answerable, Cache, FileStore
from effective.config.files import deployment_layers
from effective.config.secrets import Credentials, SecretRef
from effective.config.stores import SecretStores, provider
from effective.config.telemetry import Telemetry
from effective.cost import LLMCall, MeteredInterpreter
from effective.domain import AskLLM, CallTool, Judge
from effective.engines.absurd import AbsurdEngine
from effective.engines.sqlite import SqliteApp
from effective.interpreters.cli import ClaudePrint
from effective.interpreters.jev import Jev
from effective.interpreters.web import (
    FETCH_TOOL,
    SEARCH_TOOL,
    BraveSearch,
    HeldSearch,
    SearchProvider,
    TavilySearch,
    fetch,
    lasting,
)
from effective.keys import compose_key
from effective.layers import DomainLayer
from effective.nouns import default_roles
from effective.operating import Registration, RunRequestRecord
from effective.ops import LedgerRow
from effective.serving import Operators, operating_config
from effective.spend import TokenBudget
from effective.telemetry import otlp_jsonl_sink, sidecar_spans, traced
from examples.deep_research import kestrel, reconciler, runner
from examples.deep_research.questions import question
from examples.deep_research.settings import Reconciler, Research
from examples.deep_research.sources import DataSource

CONFIG = "RESEARCH_CONFIG"
"""The environment variable that names a deployment's YAML files."""

LOCAL = Path(__file__).parent / "deploy" / "local.yaml"
"""The deployment deep research runs as on one machine, when `RESEARCH_CONFIG` names none."""

SEARCHES = 24
"""Search requests a deployment may send: two leads a step, a query each, for a run's default
steps. A Tavily basic search costs one credit, so for Tavily it is credits."""


def _opens(name: str, purpose: str) -> SecretRef:
    return SecretRef(scope="research", name=name, purpose=purpose)


DEPLOYMENT = cfg.union(
    cfg.given("world", "live"),
    cfg.given("dir", ".deep_research"),
    cfg.given("search", "tavily"),
    cfg.given("held", False),
    cfg.given("searches", SEARCHES),
    cfg.given("tokens.claude", 1_000_000),
    cfg.given("tokens.jev", 200_000),
    cfg.given("tokens.openai", 1_000_000),
    cfg.given("model", "haiku"),
    cfg.given("reconcile", None, cfg.optional(cfg.STR)),
    cfg.given("sources", [], cfg.list_of(cfg.STR)),
    cfg.given("keys.jev", _opens("jev", "judge"), cfg.SECRET),
    cfg.given("keys.tavily", _opens("tavily", "search"), cfg.SECRET),
    cfg.given("keys.brave", _opens("brave", "search"), cfg.SECRET),
    cfg.given("keys.openai", _opens("openai", "reconcile"), cfg.SECRET),
    operating_config(default_roles((question,))),
)
"""What a deployment of deep research sets, each with the value it has before any file."""

STORE = "runs.db"
"""The store, in the deployment's directory, that every run is started in."""

SPANS = "spans.jsonl"
"""The span file, in the deployment's directory, that every run writes its spans to."""

JUDGE_TOKENS = 500
"""Tokens held on Jev's cap while a judgment runs, since a step's judgments run at once. In live
runs a judgment took about 360 input tokens at the median and about 410 at most; a run's
`jev-spend` ledger holds each judgment's estimate and its correction, to measure it again."""
READ_TOKENS = 8_000
"""Tokens held on the reading cap while a page is read, since a step reads its pages at once. In a
live crawl, reading a page with Haiku took about 6.7k tokens, summed from the usage on the
`llm:read` spans in `DIR/spans.jsonl`, where a run's own reading can be measured."""


class Keys(BaseModel):
    """Which credential opens each service."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    jev: SecretRef
    tavily: SecretRef
    brave: SecretRef
    openai: SecretRef


class Tokens(BaseModel):
    """The most tokens each service may spend, over every run in the deployment's directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    claude: int
    jev: int
    openai: int


class UnknownSources(ValueError):
    """A deployment that names sources its world does not answer."""

    def __init__(self, world: str, names: list[str]) -> None:
        super().__init__(world, names)
        self.world, self.names = world, names

    def __str__(self) -> str:
        return f"the world {self.world} has no source named " + " or ".join(self.names)


class Deployment(BaseModel):
    """`DEPLOYMENT` resolved."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    world: Literal["live", "kestrel"]
    dir: str
    search: SearchProvider
    held: bool
    searches: int
    tokens: Tokens
    model: str
    reconcile: Reconciler | None
    sources: list[str]
    keys: Keys
    operating: Operators

    @model_validator(mode="after")
    def _known_sources(self) -> Self:
        """Refuse a source the world does not answer: the open web's world has none."""
        known = kestrel.SOURCES if self.world == "kestrel" else {}
        if unknown := [name for name in self.sources if name not in known]:
            raise UnknownSources(self.world, unknown)
        return self

    @property
    def beside_the_web(self) -> list[DataSource]:
        """The sources a run may ask beside the web."""
        return [kestrel.SOURCES[name] for name in self.sources]

    @property
    def root(self) -> Path:
        return Path(self.dir)

    @property
    def store(self) -> Path:
        return self.root / STORE

    @property
    def telemetry(self) -> Telemetry:
        """The span file every run writes, as a served page reads it."""
        sink = {"kind": "otlp-jsonl", "at": str(self.root / SPANS), "content": False}
        return Telemetry.model_validate({"sink": sink, "archive": None})

    @cached_property
    def credentials(self) -> Credentials:
        """What resolves the deployment's secrets, the stores `operating.stores` names."""
        return provider(SecretStores(stores=self.operating.stores))

    @property
    def needed(self) -> list[SecretRef]:
        """The keys a run answered here needs."""
        match self.world:
            case "kestrel":
                return []
            case "live":
                searching = [] if self.held else [self.searching]
                judging = [] if self.reconcile is None else [self.keys.openai]
                return [self.keys.jev, *searching, *judging]
            case unreachable:
                assert_never(unreachable)

    @property
    def searching(self) -> SecretRef:
        """The search API's key."""
        match self.search:
            case "tavily":
                return self.keys.tavily
            case "brave":
                return self.keys.brave
            case unreachable:
                assert_never(unreachable)

    def key(self, ref: SecretRef) -> str:
        """The credential `ref` names, for the client that sends it."""
        return self.credentials(ref).reveal()

    def check_keys(self) -> None:
        """Refuse a deployment that lacks a key its runs need, naming the first."""
        for ref in self.needed:
            self.key(ref)

    def requested(self, asked: Research) -> RunRequestRecord:
        """The request to run `asked` as this deployment answers it: whether a second model judges
        its claims, and what it may ask beside the web, which decide the ops it runs, are the
        deployment's to say."""
        answered_by = [cfg.given(name, service) for name, service in self.services.items()]
        return runner.requested(
            asked, self.reconcile, cfg.union(*answered_by), self.beside_the_web
        )

    @property
    def services(self) -> dict[str, str]:
        """What answers a run here, beside the reconciler, as the run's config carries it."""
        return {"world": self.world, "search": self.search, "model": self.model}

    def answer(self, session: str) -> MeteredInterpreter:
        """What answers a run whose spans carry `session`, from the deployment's world."""
        match self.world:
            case "live":
                return live(self, session)
            case "kestrel":
                return kestrel.interpreter(
                    kestrel.Reconciling(), kestrel.PRICE, [tracing(self.root, session)]
                )
            case unreachable:
                assert_never(unreachable)


def deployment_config(environ: Mapping[str, str] = os.environ) -> cfg.Config:
    """The files `RESEARCH_CONFIG` names, or `deploy/local.yaml`, layered over `DEPLOYMENT`."""
    return deployment_layers(DEPLOYMENT, variable=CONFIG, default=[LOCAL], environ=environ)


def deployment(environ: Mapping[str, str] = os.environ) -> Deployment:
    """The deployment the files `RESEARCH_CONFIG` names set, or `deploy/local.yaml`."""
    return cfg.resolve(deployment_config(environ), Deployment)


def live(deployed: Deployment, session: str) -> MeteredInterpreter:
    """A run answered for real: the search API or the kept searches, the fetcher, `claude -p`, and
    Jev, each under its cap in the deployment's directory, with every read, judgment, and page
    answered once by its content. With `reconcile`, that OpenAI model answers the reconciler
    route."""
    root, model, reconciling = deployed.root, deployed.model, deployed.reconcile
    tools = {SEARCH_TOOL: _searcher(deployed), FETCH_TOOL: fetch}

    def tool(op: CallTool[Any]) -> Any:
        return tools[op.name](op)

    jev = Jev(
        TypeSafeClient(api_key=deployed.key(deployed.keys.jev)),
        TokenBudget(root / "jev-spend", deployed.tokens.jev),
        estimate=JUDGE_TOKENS,
    )
    # Pages are kept under each of these names, so a changed name asks for every page again.
    answered: dict[Answerable, str] = {AskLLM: model, Judge: jev.model, FETCH_TOOL: "httpx"}
    models: dict[str, LLMCall] = {}
    if reconciling is not None:
        client = OpenAI(api_key=deployed.key(deployed.keys.openai))
        models = reconciler.reconciler(root, reconciling, client, deployed.tokens.openai)
        answered |= reconciler.answered(reconciling)
    return MeteredInterpreter(
        llm=ClaudePrint(
            model, TokenBudget(root / "llm-spend", deployed.tokens.claude), estimate=READ_TOKENS
        ),
        tools=tool,
        judge=jev,
        models=models,
        cache=Cache(FileStore(root / "ops"), answered, keeps=lasting),
        domain_layers=[tracing(root, session)],
    )


def _searcher(deployed: Deployment) -> HeldSearch | BraveSearch | TavilySearch:
    """The `search` tool: the kept responses when the deployment is `held`, or else its API under
    a cap of `searches` requests."""
    root, kept = deployed.root, deployed.root / "search"
    if deployed.held:
        return HeldSearch(kept, provider=deployed.search)
    key = deployed.key(deployed.searching)
    match deployed.search:
        case "brave":
            return BraveSearch(key, TokenBudget(root / "brave-requests", deployed.searches), kept)
        case "tavily":
            return TavilySearch(key, TokenBudget(root / "tavily-credits", deployed.searches), kept)
        case unreachable:
            assert_never(unreachable)


def tracing(root: Path, session: str) -> DomainLayer:
    """The layer that writes each op's span to `root`'s span file under `session`."""
    (root / SPANS).touch()
    return traced(otlp_jsonl_sink(root / SPANS), session_id=session)


def spans_of(root: Path, session: str) -> list[dict[str, Any]]:
    """The spans the run `session` wrote to `root`'s span file, or none when it has none."""
    return sidecar_spans(spans, session_id=session) if (spans := root / SPANS).exists() else []


KEPT = "deployment-world"
"""The ledger kind of the world a store's runs are answered from."""


class OtherWorld(ValueError):
    """A deployment at a store that serves one whose runs another world answers."""

    def __init__(self, kept: str, asked: str) -> None:
        super().__init__(kept, asked)
        self.kept, self.asked = kept, asked

    def __str__(self) -> str:
        return (
            f"the store holds the runs of the world {self.kept}, and this deployment answers from"
            f" the world {self.asked}"
        )


def hold_store(engine: SqliteApp | AbsurdEngine, world: str) -> None:
    """Hold `engine`'s store for the world of the first deployment to use it, and refuse another:
    a worker in Kestrel would answer a live question with fiction."""
    row = LedgerRow(event_id=compose_key(t"deployment-world"), kind=KEPT, world=world)
    with engines.ledger(engine, None) as ledger:
        held = ledger.append(row)
    if held is not None and held["world"] != world:
        raise OtherWorld(held["world"], world)


def registration(deployed: Deployment) -> Registration:
    """The workflow `research` as `deployed` answers it. An engine is refused before it claims or
    queues a run when a key its runs need does not resolve, or when its store holds another
    world's runs."""

    def register_on(engine: Any) -> None:
        if isinstance(engine, SqliteApp | AbsurdEngine):  # not a listing of the workflows
            deployed.check_keys()
            hold_store(engine, deployed.world)
            deployed.root.mkdir(parents=True, exist_ok=True)
        chosen = {"reconcile": deployed.reconcile, "sources": deployed.sources}
        runner.registration(deployed.answer, {**deployed.services, **chosen})(engine)

    return register_on


def production(engine: Any) -> None:
    """Deep research's workflow as the deployment `RESEARCH_CONFIG` names sets it."""
    registration(deployment())(engine)
