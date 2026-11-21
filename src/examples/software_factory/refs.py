"""A snapshot of a repo's refs and the commits they reach, captured once and read without git.

The archaeology's operations (`archaeology`) read a `Snapshot` and nothing else, so a captured
snapshot replays them exactly. It holds the refs as of the capture, every commit they reach,
each commit's changed paths and, for a commit that is no merge, its stable patch id
(`git patch-id --stable`): the content fingerprint that survives a rebase and a new author.

A merge's paths are those its resolution changed: where it differs from the merge git itself
makes of its parents (`--diff-merges=remerge`). A clean merge changes none, so the merged
topic's paths stay with the topic's own commits.
"""

import subprocess
from datetime import datetime
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator


class Commit(BaseModel):
    model_config = ConfigDict(frozen=True)

    oid: str
    parents: tuple[str, ...]
    author: str
    email: str
    committed: datetime
    subject: str
    paths: frozenset[str]
    patch: str | None
    """The stable patch id, or `None` for a merge or a commit that changes nothing."""


class Snapshot(BaseModel):
    """The refs by full name (`refs/remotes/origin/main`), each symbolic ref by the ref it names,
    and every commit the refs reach, by object id."""

    model_config = ConfigDict(frozen=True)

    refs: dict[str, str]
    symbolic: dict[str, str]
    commits: dict[str, Commit]

    @model_validator(mode="after")
    def _closed(self) -> Self:
        """Every ref and every parent names a commit the snapshot holds, so no operation meets an
        object id it cannot read."""
        for ref, oid in self.refs.items():
            if oid not in self.commits:
                raise ValueError("ref", ref, "names a commit the snapshot lacks", oid)
        for commit in self.commits.values():
            for parent in commit.parents:
                if parent not in self.commits:
                    raise ValueError(
                        "commit", commit.oid, "has a parent the snapshot lacks", parent
                    )
        for ref, target in self.symbolic.items():
            if target not in self.refs:
                raise ValueError("symbolic ref", ref, "names a ref the snapshot lacks", target)
        return self


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    """Git's output as bytes: text mode would translate a `\\r` in a path into a newline."""
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, input=stdin
    ).stdout


def _text(raw: bytes) -> str:
    """Bytes as git wrote them, a byte that is no UTF-8 kept as a lone surrogate."""
    return raw.decode("utf-8", "surrogateescape")


FORMAT = "--format=%H%x00%P%x00%an%x00%ae%x00%cI%x00%s"
"""What `capture` reads of each commit, NUL-separated: none of the fields can hold a NUL."""
FIELDS = 6


def capture(repo: Path) -> Snapshot:
    """Read every ref of `repo` that names a commit, and every commit those refs reach. The refs
    are read once, and every read of history starts from the object ids read then, so a ref moving
    during the capture changes nothing in it. Each commit's paths are read on their own, so no
    path can be taken for a commit's boundary. Reads local refs only: no fetch."""
    refs: dict[str, str] = {}
    symbolic: dict[str, str] = {}
    listing = _git(
        repo, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)"
    )
    for line in _text(listing).splitlines():
        name, oid, kind, target = line.split("\0")
        if target:
            symbolic[name] = target
        elif kind == "commit":
            refs[name] = oid
    roots = sorted(set(refs.values()))
    if not roots:
        return Snapshot(refs=refs, symbolic=symbolic, commits={})

    patches: dict[str, str] = {}
    diffs = _git(repo, "log", "--no-merges", "-p", "--format=commit %H", *roots, "--")
    for line in _text(_git(repo, "patch-id", "--stable", stdin=diffs)).splitlines():
        patch, oid = line.split()
        patches[oid] = patch

    fields = _text(_git(repo, "log", "-z", FORMAT, *roots, "--"))
    values = fields.split("\0")
    commits: dict[str, Commit] = {}
    for at in range(0, len(values) - 1, FIELDS):
        oid, parents, author, email, committed, subject = values[at : at + FIELDS]
        commits[oid] = Commit(
            oid=oid,
            parents=tuple(parents.split()),
            author=author,
            email=email,
            committed=datetime.fromisoformat(committed),
            subject=subject,
            paths=_paths(repo, oid),
            patch=patches.get(oid),
        )
    return Snapshot(refs=refs, symbolic=symbolic, commits=commits)


def _paths(repo: Path, oid: str) -> frozenset[str]:
    """The paths a commit changes; for a merge, those its resolution changed against git's own
    merge of its parents (`--diff-merges=remerge`)."""
    names = _git(repo, "show", "-z", "--name-only", "--format=", "--diff-merges=remerge", oid)
    return frozenset(_text(n) for n in names.split(b"\0") if n)
