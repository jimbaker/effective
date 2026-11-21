"""The `branch-archaeology` skill's classifications as operations over a `Snapshot`.

Each operation is a pure function of a snapshot (`refs.capture`), an explicit observation time
where time matters, and the `Thresholds` a run declares. None reads git or a clock, so a run
over a recorded snapshot replays exactly. Branches are named by their full refs
(`refs/remotes/origin/main`), so a local branch named `origin/main` is a different branch.

| the skill asks an agent to remember                  | the operation                     |
|------------------------------------------------------|-----------------------------------|
| read the live line off tip dates, never version sort | `live_line`                       |
| the declared default can be stale                    | `default_line`, against `idle`    |
| match landing by ancestry, then patch, then ticket   | `landing`                         |
| rot: stalled promotion rebases, or idle too long     | `promotion`                       |
| impact: who later built on the work                  | `dependents`                      |

Integration lines are ranked by tip commit time.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import PurePosixPath

from .refs import Commit, Snapshot

REMOTES = PurePosixPath("refs/remotes")


@dataclass(frozen=True)
class Thresholds:
    """What a run declares about the repo's promotion cadence and naming.

    `idle` is how long a branch goes without a commit before it counts as rotting, and a default
    line as stale. `ticket` finds a ticket id in a subject or a branch name, as its whole match.
    `work` matches the names of work branches on the remote (`feature/`, a person's prefix). The
    remote's integration lines are its branches whose names match neither. `remote` names the
    remote whose refs are read."""

    idle: timedelta
    ticket: re.Pattern[str]
    work: re.Pattern[str]
    remote: str = "origin"


def tickets(text: str, t: Thresholds) -> frozenset[str]:
    """The ticket ids `text` names, each the pattern's whole match whatever groups it has."""
    return frozenset(m.group(0) for m in t.ticket.finditer(text))


def _name(ref: str, t: Thresholds) -> str | None:
    """A remote branch's name on the remote (`main` for `refs/remotes/origin/main`), or `None`
    for any other ref."""
    path, root = PurePosixPath(ref), REMOTES / t.remote
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else None


def _remote_branches(snapshot: Snapshot, t: Thresholds) -> dict[str, str]:
    """The remote's branches, full ref to name on the remote; its symbolic `HEAD` is no branch."""
    named = {ref: _name(ref, t) for ref in snapshot.refs}
    return {ref: name for ref, name in named.items() if name is not None}


def _variant(name: str, ticket: str) -> bool:
    """Whether a branch named `name` is a promotion rebase of `ticket`: `<ticket>-release-*`."""
    return name.startswith(ticket) and name.removeprefix(ticket).startswith("-release-")


def tip(snapshot: Snapshot, ref: str) -> Commit:
    """The commit a ref points at."""
    return snapshot.commits[snapshot.refs[ref]]


def reach(snapshot: Snapshot, oid: str) -> frozenset[str]:
    """Every commit `oid` reaches through its parents, itself included."""
    seen: set[str] = set()
    todo = [oid]
    while todo:
        c = todo.pop()
        if c not in seen:
            seen.add(c)
            todo.extend(snapshot.commits[c].parents)
    return frozenset(seen)


def lines(snapshot: Snapshot, t: Thresholds) -> list[str]:
    """The remote's integration lines, newest tip first."""
    named = [
        ref
        for ref, name in _remote_branches(snapshot, t).items()
        if not t.ticket.search(name) and not t.work.search(name)
    ]
    return sorted(named, key=lambda ref: (tip(snapshot, ref).committed, ref), reverse=True)


def live_line(snapshot: Snapshot, t: Thresholds) -> str:
    """The integration line with the newest tip commit, whatever its name."""
    return lines(snapshot, t)[0]


@dataclass(frozen=True)
class DefaultLine:
    declared: str
    live: str
    stale: bool
    """The declared default's tip is older than `idle` at the observation time."""


def default_line(snapshot: Snapshot, as_of: datetime, t: Thresholds) -> DefaultLine:
    """The remote's declared default (`origin/HEAD`) beside its live line."""
    declared = snapshot.symbolic[(REMOTES / t.remote / "HEAD").as_posix()]
    stale = as_of - tip(snapshot, declared).committed > t.idle
    return DefaultLine(declared=declared, live=live_line(snapshot, t), stale=stale)


class Landed(StrEnum):
    ANCESTOR = "ancestor"
    """The commit itself is on the line."""
    PATCH = "patch"
    """A commit on the line has the same patch id: rebased, perhaps under another author."""
    TICKET = "ticket"
    """A commit on the line names the same ticket, with a different patch."""
    NO = "not landed"


def landing(snapshot: Snapshot, oid: str, line: str, t: Thresholds) -> Landed:
    """Whether a commit is on `line`, by ancestry, then by patch id, then by ticket id."""
    return _landing(snapshot, oid, reach(snapshot, tip(snapshot, line).oid), t)


def _landing(snapshot: Snapshot, oid: str, on_line: frozenset[str], t: Thresholds) -> Landed:
    if oid in on_line:
        return Landed.ANCESTOR
    commit = snapshot.commits[oid]
    others = [snapshot.commits[c] for c in on_line]
    if commit.patch is not None and any(c.patch == commit.patch for c in others):
        return Landed.PATCH
    named = tickets(commit.subject, t)
    if named and any(named & tickets(c.subject, t) for c in others):
        return Landed.TICKET
    return Landed.NO


class State(StrEnum):
    LANDED = "landed"
    ACTIVE = "staged-active"
    ROTTING = "staged-rotting"


@dataclass(frozen=True)
class Promotion:
    state: State
    idle: timedelta
    """The observation time less the branch's tip commit time."""
    stalled: tuple[str, ...]
    """The `<ticket>-release-*` refs of each promotion no line took up, oldest first."""


def promotion(snapshot: Snapshot, branch: str, as_of: datetime, t: Thresholds) -> Promotion:
    """A work branch's promotion state against the live line, as of `as_of`.

    The branch's work is the commits only it reaches that change a path; a release cut or an
    empty marker carries none. Landed when `landing` finds every piece of work on the live line.
    Otherwise rotting when a promotion stalled or the branch is idle longer than `idle`, and
    active when neither. A ticket's promotion stalled when it has `-release-` variants, no
    integration line names it, and the live line has a commit after its last variant; each
    ticket the branch's name or its work names is judged apart."""
    live = live_line(snapshot, t)
    head = tip(snapshot, branch)
    on_live = reach(snapshot, tip(snapshot, live).oid)
    work = [c for c in reach(snapshot, head.oid) - on_live if snapshot.commits[c].paths]
    idle = as_of - head.committed
    if all(_landing(snapshot, c, on_live, t) is not Landed.NO for c in work):
        return Promotion(state=State.LANDED, idle=idle, stalled=())
    named = tickets(branch, t).union(*(tickets(snapshot.commits[c].subject, t) for c in work))
    stalled = tuple(v for k in sorted(named) for v in _stalled(snapshot, k, live, t))
    state = State.ROTTING if stalled or idle > t.idle else State.ACTIVE
    return Promotion(state=state, idle=idle, stalled=stalled)


def _stalled(snapshot: Snapshot, ticket: str, live: str, t: Thresholds) -> tuple[str, ...]:
    """The promotion variants of `ticket` when its promotion stalled, oldest first; else none."""
    variants = sorted(
        (ref for ref, name in _remote_branches(snapshot, t).items() if _variant(name, ticket)),
        key=lambda ref: (tip(snapshot, ref).committed, ref),
    )
    if not variants:
        return ()
    if tip(snapshot, live).committed <= tip(snapshot, variants[-1]).committed:
        return ()
    for line in lines(snapshot, t):
        for c in reach(snapshot, tip(snapshot, line).oid):
            if ticket in tickets(snapshot.commits[c].subject, t):
                return ()
    return tuple(variants)


def dependents(snapshot: Snapshot, oid: str) -> list[Commit]:
    """Later commits by someone else that build on `oid`: each reaches `oid` or a commit with its
    patch id, and changes a path `oid` changed (a merge, by its resolution). Oldest first."""
    commit = snapshot.commits[oid]
    roots = {oid} | {
        c.oid for c in snapshot.commits.values() if commit.patch and c.patch == commit.patch
    }
    found = [
        c
        for c in snapshot.commits.values()
        if c.email != commit.email
        and c.oid not in roots
        and c.paths & commit.paths
        and roots & reach(snapshot, c.oid)
    ]
    return sorted(found, key=lambda c: (c.committed, c.oid))
