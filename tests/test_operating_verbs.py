"""The operating verbs as data: `verbs()` declares each verb once, the command line is built from
it, and the module's table of verbs is the table `verbs()` holds."""

import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from _office import office_store, register_office, spawn_office
from pydantic import ValidationError

from effective import nouns, operating
from effective.cli import CommandDeclaredTwice
from effective.command import Records
from effective.config.combinator import declarations
from effective.permission import Governance

_ROW = re.compile(r"^\| (`.+?| ) +\| (?:`(\w+)`| ) +\| (.*?) *\| (`.+?) +\|$")


def _kind(model) -> str:
    """How the table names what a verb reads or writes: a record's kind, or governance JSON."""
    return "governance JSON" if model is Governance else f"`{model.model_fields['kind'].default}`"


def _tabled() -> list[tuple[str, str, str, tuple[str, ...]]]:
    """The module docstring's table, a row for each verb it names."""
    doc = operating.__doc__ or ""
    found = []
    for line in doc.splitlines():
        if matched := _ROW.match(line):
            commands, function, reads, writes = matched.groups()
            kinds = tuple(re.findall(r"`[\w-]+`", writes))
            if not commands.strip():  # a continuation row: more of the row above's records
                found[-1] = (*found[-1][:3], found[-1][3] + kinds)
                continue
            for named in re.findall(r"`([^`]+)`", commands):
                noun, verb, *_ = named.split()
                found.append((f"{noun} {verb}", function, reads, kinds))
    return found


def _declared(verbs) -> list[tuple[str, str, str, tuple[str, ...]]]:
    """A row for each verb `verbs` declares, in the table's terms."""
    return [
        (
            verb.name,
            verb.calls.__name__,
            "" if verb.reads is None else _kind(verb.reads),
            tuple(_kind(writes) for writes in verb.writes),
        )
        for verb in verbs
    ]


def test_the_module_s_table_is_the_table_of_the_declared_verbs():
    assert sorted(_tabled()) == sorted(_declared(nouns.verbs(register_office)))


def test_each_verb_is_declared_once():
    names = [verb.name for verb in nouns.verbs(register_office)]
    assert len(names) == len(set(names))


def test_a_system_s_verbs_are_declared_only_with_its_registration():
    bare = {verb.name for verb in nouns.verbs()}
    mounted = {verb.name for verb in nouns.verbs(register_office)}
    assert mounted - bare == {
        "run start",
        "run story",
        "workflow list",
        "workflow show",
        "worker start",
    }


def test_two_verbs_of_one_name_are_refused():
    (listed, *_) = nouns.verbs()
    with pytest.raises(CommandDeclaredTwice):
        operating.entries([listed, listed], {"run": "the runs"})


_FIELDS = ("about", "config", "model", "calls", "does", "writes")
"""The fields a verb declares after its name, in order."""


@pytest.mark.parametrize(
    "name", ["run", "run list extra", "Run list", "run  list", "run list-", "run list--all"]
)
def test_a_verb_named_other_than_by_a_noun_and_a_verb_is_refused(name):
    (listed, *_) = nouns.verbs()
    with pytest.raises(operating.NotAVerbName):
        operating.Verb(name, *[getattr(listed, field) for field in _FIELDS])


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_a_verb_reads_its_records_from_the_stream_it_is_given(kind, tmp_path: Path):
    with office_store(kind, tmp_path) as (engine, url, queue):
        spawn_office(engine)
        stream = "".join(
            asked.model_dump_json() + "\n" for asked in operating.approvals(url, queue=queue)
        )
        (approving,) = [verb for verb in nouns.verbs() if verb.name == "approval approve"]
        chosen = operating.Deciding(
            store=url,
            queue=queue,
            format=None,
            by="controller",
            approvals="-",
            policy=None,
            reason=None,
        )
        said = approving.does(chosen, operating.Surface(lambda: stream))
        assert isinstance(said, Records)
        assert isinstance(said.found, list)
        decided = [found for found in said.found if isinstance(found, operating.DecisionRecord)]
        assert decided == said.found
        assert [one.took_effect for one in decided] == [True]
        assert operating.approvals(url, queue=queue) == []


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_a_worker_runs_on_a_thread_that_owns_no_signals(kind, tmp_path: Path):
    with office_store(kind, tmp_path) as (_, url, queue):
        operating.start(url, register_office, "note", {"run_id": "r"}, queue=queue)
        (working,) = [verb for verb in nouns.verbs(register_office) if verb.name == "worker start"]
        chosen = operating.WorkerStarted(store=url, queue=queue, format=None, until_empty=True)
        with ThreadPoolExecutor(1) as pool:
            said = pool.submit(working.does, chosen, operating.Surface(str)).result()
        assert isinstance(said, Records)
        assert operating.queue_counts(url, queue=queue).runs == {"completed": 1}


_STORE_FREE = {"workflow list", "workflow show"}
"""The verbs that read only the system's registration."""


@pytest.mark.parametrize(
    "verb",
    [verb for verb in nouns.verbs(register_office) if verb.name not in _STORE_FREE],
    ids=lambda verb: verb.name,
)
def test_a_verb_over_a_store_declares_one_that_must_be_named(verb):
    assert ("store",) in declarations(verb.config)
    assert ("store",) not in verb.config.values
    with pytest.raises(ValidationError) as refused:
        verb.model.model_validate({"store": ""})
    assert ("store",) in {error["loc"] for error in refused.value.errors()}


@pytest.mark.parametrize(
    "verb",
    [verb for verb in nouns.verbs() if verb.model in (operating.OneRun, operating.GraphShown)],
    ids=lambda verb: verb.name,
)
def test_a_verb_over_one_run_declares_its_task_id_for_the_caller_to_name(verb):
    assert ("task",) in declarations(verb.config)
    assert ("task",) not in verb.config.values
    with pytest.raises(ValidationError, match="task"):
        verb.model(store="office.db")
