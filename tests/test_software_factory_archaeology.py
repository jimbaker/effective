"""The archaeology's operations on the synthetic ledger repo (`examples.software_factory.fixture`).

Each operation reads one snapshot captured from the built repo, at the fixture's observation
time, so each row below is the classification the `branch-archaeology` skill asks for:

| the operation  | on the fixture                                                           |
|----------------|--------------------------------------------------------------------------|
| `live_line`    | `origin/py314-pg17`, though version sort would pick `release-2.10.0`     |
| `default_line` | `origin/master`, stale                                                   |
| `landing`      | LED-101's commit landed by patch, under the integrator; LED-202 not      |
| `promotion`    | LED-101 landed; LED-202 rotting on its stalled rebases; local notes      |
|                | active                                                                   |
| `dependents`   | the integrator's later retry builds on LED-101 through its rebased copy; |
|                | the author's own later work is no dependent                              |

The rest change the snapshot, or build a small repo, to reach a case the fixture lacks.
"""

import os
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from examples.software_factory import archaeology as arch
from examples.software_factory import fixture
from examples.software_factory.refs import Commit, Snapshot, capture

AS_OF = datetime.fromisoformat(fixture.AS_OF)
T = arch.Thresholds(
    idle=timedelta(days=180),
    ticket=re.compile(r"\b[A-Z]+-\d+\b"),
    work=re.compile(r"^(feature|sam)/"),
)
SAM, REN = "sam.rivera@example.org", "ren.castillo@example.org"
LIVE = "refs/remotes/origin/py314-pg17"
LED_101 = "refs/remotes/origin/feature/LED-101-batch-posting"
LED_202 = "refs/remotes/origin/feature/LED-202-fx-rates"
VARIANTS = ("refs/remotes/origin/LED-202-release-2.9", "refs/remotes/origin/LED-202-release-2.10")
NOTES = "refs/heads/sam/ledger-notes"


@pytest.fixture(scope="module")
def ledger(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return fixture.build(tmp_path_factory.mktemp("archaeology") / "ledger")


@pytest.fixture(scope="module")
def snap(ledger: Path) -> Snapshot:
    return capture(ledger)


def by_subject(snap: Snapshot, subject: str, email: str) -> str:
    (oid,) = [c.oid for c in snap.commits.values() if c.subject == subject and c.email == email]
    return oid


def with_refs(snap: Snapshot, refs: dict[str, str]) -> Snapshot:
    return snap.model_copy(update={"refs": {**snap.refs, **refs}})


def git(repo: Path, *args: str, who: tuple[str, str] = ("Ren Castillo", REN)) -> str:
    name, email = who
    when = "2026-06-29T10:00:00+00:00"
    env = {"PATH": os.environ["PATH"], "HOME": os.devnull, "GIT_CONFIG_GLOBAL": os.devnull}
    env |= {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": when}
    env |= {"GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": when}
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout


def test_the_live_line_is_the_newest_tip_and_the_default_is_stale(snap: Snapshot) -> None:
    assert arch.default_line(snap, AS_OF, T) == arch.DefaultLine(
        declared="refs/remotes/origin/master", live=LIVE, stale=True
    )


@pytest.mark.parametrize(
    ("ref", "to"),
    [
        pytest.param("refs/heads/origin/py314-pg17", "refs/remotes/origin/master", id="shadow"),
        pytest.param("refs/remotes/origin/sam/ledger-notes", NOTES, id="published work"),
    ],
)
def test_the_live_line_ignores_what_is_no_integration_line(
    snap: Snapshot, ref: str, to: str
) -> None:
    assert arch.live_line(with_refs(snap, {ref: snap.refs[to]}), T) == LIVE


@pytest.mark.parametrize(
    ("subject", "email", "landed"),
    [
        ("LED-101 Post entries in batches", SAM, arch.Landed.PATCH),
        ("LED-101 Post entries in batches", REN, arch.Landed.ANCESTOR),
        ("LED-202 Convert balances at posting time", SAM, arch.Landed.NO),
    ],
)
@pytest.mark.parametrize("ticket", [r"\b[A-Z]+-\d+\b", r"\b([A-Z]+)-\d+\b", r"\b([A-Z]+)-(\d+)\b"])
def test_landing(
    snap: Snapshot, subject: str, email: str, landed: arch.Landed, ticket: str
) -> None:
    t = arch.Thresholds(idle=T.idle, ticket=re.compile(ticket), work=T.work)
    assert arch.landing(snap, by_subject(snap, subject, email), LIVE, t) is landed


def test_landing_by_ticket_when_the_patch_changed(snap: Snapshot) -> None:
    oid = by_subject(snap, "LED-101 Post entries in batches", SAM)
    commit = snap.commits[oid].model_copy(update={"patch": "a patch no line carries"})
    changed = snap.model_copy(update={"commits": {**snap.commits, oid: commit}})
    assert arch.landing(changed, oid, LIVE, T) is arch.Landed.TICKET


@pytest.mark.parametrize(
    ("branch", "state", "stalled"),
    [
        (LED_101, arch.State.LANDED, ()),
        (LED_202, arch.State.ROTTING, VARIANTS),
        (NOTES, arch.State.ACTIVE, ()),
    ],
)
@pytest.mark.parametrize("ticket", [r"\b[A-Z]+-\d+\b", r"\b([A-Z]+)-(\d+)\b"])
def test_promotion(
    snap: Snapshot, branch: str, state: arch.State, stalled: tuple, ticket: str
) -> None:
    t = arch.Thresholds(idle=T.idle, ticket=re.compile(ticket), work=T.work)
    got = arch.promotion(snap, branch, AS_OF, t)
    assert (got.state, got.stalled) == (state, stalled)


def test_idle_alone_is_rot(snap: Snapshot) -> None:
    later = AS_OF + T.idle + timedelta(days=1)
    assert arch.promotion(snap, NOTES, later, T).state is arch.State.ROTTING


def test_a_promotion_a_line_took_up_is_not_stalled(snap: Snapshot) -> None:
    took_up = with_refs(snap, {"refs/remotes/origin/release-2.9.1": snap.refs[VARIANTS[0]]})
    assert arch.promotion(took_up, LED_202, AS_OF, T).stalled == ()


def test_a_promotion_the_live_line_has_not_passed_is_not_stalled(snap: Snapshot) -> None:
    landed = by_subject(snap, "LED-101 Post entries in batches", REN)
    assert arch.promotion(with_refs(snap, {LIVE: landed}), LED_202, AS_OF, T).stalled == ()


def test_a_stall_shows_beside_other_landed_work(ledger: Path, tmp_path: Path) -> None:
    repo = tmp_path / "mix"
    git(tmp_path, "clone", "--quiet", str(ledger), str(repo))
    git(repo, "fetch", "--quiet", str(ledger), "+refs/remotes/*:refs/remotes/*")
    git(repo, "switch", "--quiet", "--detach", LED_202)
    git(repo, "merge", "--quiet", "--no-edit", LED_101)
    git(repo, "update-ref", "refs/remotes/origin/feature/mix", "HEAD")
    got = arch.promotion(capture(repo), "refs/remotes/origin/feature/mix", AS_OF, T)
    assert (got.state, got.stalled) == (arch.State.ROTTING, VARIANTS)


def test_a_stall_shows_when_only_the_branch_names_the_ticket(snap: Snapshot) -> None:
    unnamed = {
        oid: c.model_copy(update={"subject": c.subject.removeprefix("LED-202 ")})
        for oid, c in snap.commits.items()
    }
    got = arch.promotion(snap.model_copy(update={"commits": unnamed}), LED_202, AS_OF, T)
    assert got.stalled == VARIANTS


def test_a_release_cut_carries_no_work(snap: Snapshot) -> None:
    variant = snap.commits[snap.refs[VARIANTS[1]]]
    copy = Commit(
        oid="0" * 40,
        parents=(snap.refs[LIVE],),
        author="Ren Castillo",
        email=REN,
        committed=AS_OF - timedelta(hours=1),
        subject=variant.subject,
        paths=variant.paths,
        patch=variant.patch,
    )
    landed = snap.model_copy(
        update={"commits": {**snap.commits, copy.oid: copy}, "refs": {**snap.refs, LIVE: copy.oid}}
    )
    assert arch.promotion(landed, VARIANTS[1], AS_OF, T).state is arch.State.LANDED


def test_dependents_follow_the_rebased_copy(snap: Snapshot) -> None:
    oid = by_subject(snap, "LED-101 Post entries in batches", SAM)
    assert [c.subject for c in arch.dependents(snap, oid)] == ["Retry a failed posting batch"]


def test_the_authors_own_later_work_is_no_dependent(snap: Snapshot) -> None:
    oid = by_subject(snap, "LED-202 Add exchange rates", SAM)
    assert arch.dependents(snap, oid) == []


def test_a_merge_resolution_is_a_dependent(tmp_path: Path) -> None:
    ada, bo = ("Ada Moss", "ada@example.org"), ("Bo Park", "bo@example.org")
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    (tmp_path / "f").write_text("a\n")
    git(tmp_path, "add", "f")
    git(tmp_path, "commit", "--quiet", "-m", "base", who=ada)
    git(tmp_path, "switch", "--quiet", "-c", "topic")
    (tmp_path / "f").write_text("b\n")
    (tmp_path / "new\nline").write_text("x\n")
    git(tmp_path, "add", "--all")
    git(tmp_path, "commit", "--quiet", "-m", "topic", who=ada)
    git(tmp_path, "switch", "--quiet", "main")
    (tmp_path / "f").write_text("c\n")
    git(tmp_path, "commit", "--quiet", "-am", "main", who=ada)
    with pytest.raises(subprocess.CalledProcessError):
        git(tmp_path, "merge", "--quiet", "topic", who=bo)
    (tmp_path / "f").write_text("resolved\n")
    git(tmp_path, "add", "f")
    git(tmp_path, "commit", "--quiet", "-m", "merge", who=bo)
    snap = capture(tmp_path)
    topic = by_subject(snap, "topic", "ada@example.org")
    assert snap.commits[topic].paths == {"f", "new\nline"}
    assert [c.subject for c in arch.dependents(snap, topic)] == ["merge"]


def test_a_snapshot_holds_every_commit_its_refs_reach(snap: Snapshot) -> None:
    missing = {**snap.refs, "refs/heads/gone": "f" * 40}
    with pytest.raises(ValidationError, match="gone"):
        Snapshot(refs=missing, symbolic=snap.symbolic, commits=snap.commits)


def test_a_snapshot_replays_from_its_record(snap: Snapshot, tmp_path: Path) -> None:
    (tmp_path / "snap.json").write_text(snap.model_dump_json())
    replayed = Snapshot.model_validate_json((tmp_path / "snap.json").read_text())
    assert arch.default_line(replayed, AS_OF, T) == arch.default_line(snap, AS_OF, T)
    assert replayed == snap


def test_a_clean_merge_changes_no_path(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("".join(f"{n}\n" for n in range(1, 9)))
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    git(tmp_path, "add", "f")
    git(tmp_path, "commit", "--quiet", "-m", "base")
    git(tmp_path, "switch", "--quiet", "-c", "top")
    (tmp_path / "f").write_text("".join(f"{n}\n" for n in ["one", 2, 3, 4, 5, 6, 7, 8]))
    git(tmp_path, "commit", "--quiet", "-am", "top")
    git(tmp_path, "switch", "--quiet", "main")
    (tmp_path / "f").write_text("".join(f"{n}\n" for n in [1, 2, 3, 4, 5, 6, 7, "eight"]))
    git(tmp_path, "commit", "--quiet", "-am", "bottom")
    git(tmp_path, "merge", "--quiet", "--no-edit", "top")
    snap = capture(tmp_path)
    assert snap.commits[snap.refs["refs/heads/main"]].paths == frozenset()


@pytest.mark.parametrize("name", ["a\rb", "a\x1eb", "a\nb"])
def test_a_path_is_captured_as_named(tmp_path: Path, name: str) -> None:
    git(tmp_path, "init", "--quiet", "--initial-branch=main")
    (tmp_path / name).write_text("x\n")
    git(tmp_path, "add", "--all")
    git(tmp_path, "commit", "--quiet", "-m", "add")
    snap = capture(tmp_path)
    assert snap.commits[snap.refs["refs/heads/main"]].paths == {name}
