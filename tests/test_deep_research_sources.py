"""A search that asks sources beside the web: which it asks and why, what it pays, and how it waits
for one that limits how often it is asked."""

from dataclasses import replace
from datetime import UTC, datetime
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from test_agentfirm_story import said, steps, unsaid
from test_deep_research import asked, deploying, signed_in
from test_deep_research_story import read_back, unasked

from effective import operating, storyread
from effective.engines import TaskState
from effective.search import Round
from effective.testing import HeldClock
from examples.deep_research import __main__ as command
from examples.deep_research import deployment, kestrel, runner
from examples.deep_research.kestrel import EVERY, FACTS, ORBIT, PRICE, SOURCES, Reconciling
from examples.deep_research.research import Evidence, Finding, Lead, askable, into_evidence
from examples.deep_research.sources import set_aside

ALL = list(SOURCES.values())
REGISTRY, ARCHIVE = "registry", "archive"


def wanting(subject: str, *facts: str, **settings: Any) -> operating.RunRequestRecord:
    cells = {fact: (FACTS | ORBIT)[fact] for fact in facts}
    return runner.requested(
        asked(question=subject, cells=cells, **{"steps": 12, **settings}), sources=ALL
    )


def answered(root: Path, wanted: operating.RunRequestRecord) -> tuple[dict[str, Any], Any]:
    """A run's report, and its story read back by a reader that can ask nothing."""
    world = Reconciling()
    register = runner.registration(lambda _: kestrel.interpreter(world, PRICE))
    done = runner.investigate(root / "runs.db", register, wanted)
    return done.report, read_back(root / "runs.db", runner.registration(unasked), done.task)


@pytest.mark.spine
def test_a_paid_source_is_asked_when_the_web_disagrees_and_the_story_says_its_price(tmp_path):
    report, read = answered(tmp_path, wanting("Kestrel probe", "orbit"))
    assert report["cells"]["orbit"]["value"] == "512 km"
    assert kestrel.MEASURED in report["cells"]["orbit"]["sources"]
    assert report["charged"] == SOURCES[ARCHIVE].price
    assert report["cost"] > report["charged"], "the models' calls cost too"
    chose = [text for does, _, text in said(read.parts) if does == "Choose where to look"]
    assert (
        "ask the telemetry archive for “Kestrel probe the final orbit it settled in” "
        "($0.25 of the $0.50 left for records, judged 90% likely to settle it)"
    ) in "; ".join(chose)
    assert unsaid(read.parts) == []


@pytest.mark.parametrize(
    ("budget", "charged", "settled"),
    [(1.0, 0.25, True), (0.5, 0.0, False), (0.4, 0.0, False)],
    ids=["worth it", "all that is set aside", "more than is set aside"],
)
def test_a_run_pays_a_source_only_what_its_chance_is_worth_and_stays_in_its_budget(
    tmp_path, budget, charged, settled
):
    report, read = answered(tmp_path, wanting("Kestrel probe", "orbit", budget=budget))
    assert (report["charged"], report["cells"]["orbit"] is not None) == (charged, settled)
    assert report["cost"] <= budget
    refusals = [text for _, _, text in said(read.parts) if "Not worth $0.25" in text]
    assert bool(refusals) is not settled


@pytest.mark.parametrize(("sources", "stopped"), [([], "steps"), (ALL, "budget")])
def test_models_may_not_spend_what_is_set_aside_for_records(tmp_path, sources, stopped):
    """Two reads at 20 cents leave the models money under 60 cents, and none under half of it."""
    wanted = runner.requested(
        asked(question="Kestrel probe", cells=ORBIT, budget=0.6, steps=1), sources=sources
    )
    register = runner.registration(lambda _: kestrel.interpreter(Reconciling(), 0.2))
    assert runner.investigate(tmp_path / "runs.db", register, wanted).report["stopped"] == stopped


@pytest.mark.spine
def test_a_run_waits_for_a_source_asked_too_often_only_when_nothing_else_is_left(tmp_path):
    clock, store = HeldClock(datetime(2026, 1, 1, tzinfo=UTC)), tmp_path / "runs.db"
    world = Reconciling(clock)
    register = runner.registration(lambda _: kestrel.interpreter(world, PRICE))

    def stands() -> Any:
        operating.work(store, register, until_empty=True)
        with operating.opened(store, "default") as engine:
            return engine.fetch_task_result(run.task_id)

    with clock:
        (run,) = operating.start_runs(store, register, [wanting("Merlin probe", *FACTS)])
        assert stands().state == TaskState.SLEEPING
        clock.advance(EVERY / 2)
        assert stands().state == TaskState.SLEEPING
        clock.advance(EVERY / 2)
        ended = stands()
    assert ended.state == TaskState.COMPLETED
    assert ended.result["cells"]["operator"]["value"] == "harbor institute"
    read = read_back(store, runner.registration(unasked), run.task_id)
    told = [one.does for one in steps(read.parts) if one.does.startswith(("Ask", "Wait"))]
    ask, wait = "Ask a source that keeps records", "Wait until the source can be asked"
    assert told == [ask, ask, wait, ask]
    asks = [one.outcome for one in steps(read.parts) if one.does == ask]
    assert [one.standing for one in asks if one] == [None, "refused", None]
    again = "Asked too often: the mission registry can be asked again at 00:00:20 UTC"
    assert [one.text for one in asks if one and one.standing] == [again]
    assert unsaid(read.parts) == []
    assert isinstance(read.ends, storyread.Returned)


NOW = datetime(2031, 1, 1, tzinfo=UTC)
SEARCH = Lead("launch", "a search")
ASKING = Lead("launch", "a", REGISTRY)
OTHER = Lead("operator", "b", REGISTRY)
PAID, PAID_TOO = Lead("orbit", "c", ARCHIVE), Lead("launch", "d", ARCHIVE)
RESTING = replace(ASKING, after=NOW)


@pytest.mark.parametrize(
    ("queue", "left", "asks"),
    [
        ([SEARCH, ASKING, PAID], 1.0, [SEARCH, ASKING, PAID]),
        ([ASKING, OTHER], 1.0, [OTHER]),
        ([RESTING, SEARCH], 1.0, [SEARCH]),
        ([RESTING, OTHER, SEARCH], 1.0, [OTHER, SEARCH]),
        ([RESTING], 1.0, [RESTING]),
        ([replace(OTHER, after=NOW), ASKING], 1.0, [ASKING]),
        ([replace(PAID, after=NOW), PAID_TOO], 0.3, [PAID_TOO]),
        ([PAID, PAID_TOO], 0.3, [PAID]),
        ([PAID, PAID_TOO], 0.5, [PAID, PAID_TOO]),
        ([SEARCH, PAID], 0.1, [SEARCH]),
    ],
    ids=[
        "each source at once",
        "one ask of a source that takes one, the likelier",
        "one resting waits behind a search",
        "one rested is asked",
        "one resting, alone",
        "one resting leaves the source to one that is ready",
        "one resting leaves the money to one that is ready",
        "as many as the money pays for",
        "both, when it pays for both",
        "none it cannot pay for",
    ],
)
def test_a_round_asks_each_source_as_often_as_it_may(queue, left, asks):
    worth = {ASKING: 0.7, OTHER: 0.8, PAID: 0.9, PAID_TOO: 0.6}
    evidence = Evidence("", {}, worth=worth, sources=SOURCES, left=left)
    assert [queue[i] for i in askable(queue, evidence)] == asks


@pytest.mark.parametrize("when", ["in the round that found it", "in a round before"])
def test_a_lead_found_while_its_source_rests_waits_with_the_others(when):
    said = Finding((), (), again=NOW)
    at_once = when == "in the round that found it"
    step = into_evidence(
        Round(
            value=Evidence("", {"launch": "", "operator": ""}, sources=SOURCES),
            rest=[] if at_once else [RESTING],
            expanded=[(ASKING, said)] if at_once else [(SEARCH, Finding((), (OTHER,)))],
            scored=[(OTHER, 0.9)],
        )
    )
    assert {lead: lead.after for lead in step.queue} == {ASKING: NOW, OTHER: NOW}


@pytest.mark.parametrize(
    ("budget", "sources", "aside"),
    [(1.0, ALL, 0.5), (0.4, ALL, 0.0), (1.0, [SOURCES[REGISTRY]], 0.0), (1.0, [], 0.0)],
    ids=["buys one", "buys none", "none charges", "no sources"],
)
def test_money_is_set_aside_only_when_it_buys_a_record(budget, sources, aside):
    assert set_aside(budget, sources) == aside


def test_a_web_search_keeps_the_key_it_had_before_there_were_sources():
    """A recorded run is served by its keys, so a web lead's may not move."""
    assert (
        Lead("launch", kestrel.LAUNCH_SEED).key.stored() == "lead:launch,sha256-98b9b6877938b685"
    )
    assert len({Lead("launch", "a", source).key for source in ("web", REGISTRY, ARCHIVE)}) == 3


def test_a_run_asked_before_there_were_sources_asks_none():
    params = runner.requested(asked()).params
    assert "sources" not in params
    assert runner.asked_of(params).sources == ()


def test_a_run_of_the_web_alone_is_read_where_sources_were_added_since(tmp_path):
    before = deploying(tmp_path, world="kestrel", sources=[])
    runner.investigate(before.store, deployment.registration(before), before.requested(asked()))
    since = before.model_copy(update={"sources": [REGISTRY, ARCHIVE]})
    (run,) = operating.runs(before.store)
    read = read_back(before.store, deployment.registration(since), run.task_id)
    assert isinstance(read.ends, storyread.Returned)


def test_a_run_is_refused_where_its_sources_are_not_answered(tmp_path):
    here = deploying(tmp_path, world="kestrel", sources=[REGISTRY])
    there = here.model_copy(update={"sources": []})
    with pytest.raises(runner.Incomplete, match="the run was asked of another deployment"):
        runner.investigate(here.store, deployment.registration(there), here.requested(asked()))


@pytest.fixture
def beside(tmp_path, monkeypatch) -> Path:
    """Kestrel deployed with its sources, as `deploy/sources.yaml` names them, in `tmp_path`."""
    here = tmp_path / "here.yaml"
    here.write_text(f"dir: {tmp_path}\n")
    layers = [deployment.LOCAL.with_name(name) for name in ("kestrel.yaml", "sources.yaml")]
    monkeypatch.setenv(deployment.CONFIG, ":".join(map(str, [*layers, here])))
    return tmp_path


def test_the_command_says_what_was_spent_on_records_and_draws_the_run(beside, capsys):
    asks = f"orbit={ORBIT['orbit']}"
    assert command.main(["research", "Kestrel probe", asks]) == 0
    printed = capsys.readouterr().out
    assert "512 km" in printed
    assert "of $1.00, $0.25 of it for records, in" in printed
    store = str(beside / deployment.STORE)
    (run,) = operating.runs(store)
    drawn = ["run", "graph", str(run.task_id), "--store", store, "--view", "phases"]
    assert command.main(drawn) == 0
    assert "ask" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("limit", "said"),
    [
        ("1.00", "Up to $0.50 of a question's limit may buy records from the telemetry archive"),
        ("0.40", None),
    ],
    ids=["enough for a record", "too little for one"],
)
def test_the_form_says_how_much_may_buy_records_before_a_person_starts(
    beside, monkeypatch, limit, said
):
    store = beside / deployment.STORE
    operating.store_init(str(store))
    client = signed_in(store, "researcher", monkeypatch)
    typed = {"subjects": "Kestrel probe", "facts": ORBIT["orbit"], "limit": limit}
    shown = client.get("/ask", params=typed).raise_for_status().text
    assert "Ready to start" in shown
    if said is None:
        assert "buy records" not in shown
    else:
        assert f"{said}, at $0.25 each." in " ".join(unescape(shown).split())


@pytest.mark.parametrize(("world", "name"), [("live", REGISTRY), ("kestrel", "library")])
def test_a_deployment_names_only_sources_its_world_answers(tmp_path, world, name):
    with pytest.raises(ValueError, match=f"the world {world} has no source named {name}"):
        deploying(tmp_path, world=world, sources=[name])
