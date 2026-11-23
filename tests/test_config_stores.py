"""Where a credential comes from: a store per scope, the environment or a directory of files,
chosen by a config the host resolves and the run never admits, so one run resolved through two
stores writes one tape."""

import traceback
from typing import Any

import pytest

from effective.api import Effect, step
from effective.checkpoints import read_sqlite_conn
from effective.config.combinator import given, resolve
from effective.config.secrets import Secret, SecretRef
from effective.config.stores import (
    DirectoryStore,
    SecretStores,
    Unresolved,
    by_scope,
    directory,
    environ,
    provider,
)
from effective.domain import CallTool, DomainOp
from effective.handlers.durable import DurableHandler

CANARY = "canary-0d5e7a"
REF = SecretRef(scope="firm", name="odoo", purpose="erp")
VARIABLES = {"odoo": "EFFECTIVE_ODOO_PASSWORD"}


@pytest.fixture
def mounted(tmp_path):
    """A directory holding the firm's Odoo password as a file, as a secret mount writes it, beside
    a directory outside it that holds the canary too."""
    store, outside = tmp_path / "store", tmp_path / "outside"
    (store / "firm").mkdir(parents=True)
    (store / "firm" / "odoo").write_text(CANARY + "\n")
    outside.mkdir()
    (outside / "ledger").write_text(CANARY)
    (outside / "feed").write_text(CANARY)
    return store


def test_the_environment_holds_a_credential_in_the_variable_its_store_names(monkeypatch):
    monkeypatch.setenv("EFFECTIVE_ODOO_PASSWORD", CANARY)
    assert environ(VARIABLES)(REF).reveal() == CANARY


def test_a_directory_holds_a_credential_as_a_file_under_its_scope(mounted):
    assert directory(mounted)(REF).reveal() == CANARY


@pytest.mark.parametrize(
    ("store", "ref"),
    [
        ("environ", SecretRef(scope="firm", name="ledger", purpose="erp")),
        ("directory", SecretRef(scope="firm", name="absent", purpose="erp")),
        ("directory", SecretRef(scope="Firm", name="odoo", purpose="erp")),
        ("directory", SecretRef(scope="firm", name="../odoo", purpose="erp")),
        ("directory", SecretRef(scope="firm", name="ledger", purpose="erp")),
        ("directory", SecretRef(scope="bank", name="feed", purpose="statements")),
        ("directory", SecretRef(scope="firm", name="blob", purpose="erp")),
    ],
    ids=[
        "a name with no variable",
        "an absent file",
        "not a segment",
        "a parent path",
        "a file linked out of the store",
        "a scope linked out of the store",
        "bytes that are not UTF-8",
    ],
)
def test_a_store_without_the_credential_names_the_reference_only(monkeypatch, mounted, store, ref):
    monkeypatch.setenv("EFFECTIVE_ODOO_PASSWORD", CANARY)
    outside = mounted.parent / "outside"
    (mounted / "odoo").write_text(CANARY)  # where `firm/../odoo` would lead
    (mounted / "Firm").symlink_to(mounted / "firm")  # where `Firm/odoo` would lead
    (mounted / "firm" / "ledger").symlink_to(outside / "ledger")
    (mounted / "bank").symlink_to(outside)
    (mounted / "firm" / "blob").write_bytes(CANARY.encode() + b"\xff")
    stores = {"environ": environ(VARIABLES), "directory": directory(mounted)}
    with pytest.raises(Unresolved) as refused:
        stores[store](ref)
    error = refused.value
    assert (error.ref, error.__cause__, error.__context__) == (ref, None, None)
    told = [str(error), repr(error), "".join(traceback.format_exception(error))]
    assert not [text for text in told if CANARY in text]


def test_a_relative_directory_is_where_the_store_was_built(monkeypatch, mounted):
    monkeypatch.chdir(mounted.parent)
    store = directory("store")
    monkeypatch.chdir(mounted.parent / "outside")
    assert store(REF).reveal() == CANARY


def test_a_link_inside_the_store_is_followed(mounted):
    """Kubernetes mounts each secret as a link into a dated directory beside it."""
    dated = mounted / "..2026_11_14" / "firm"
    dated.mkdir(parents=True)
    (dated / "feed").write_text("rotated")
    (mounted / "firm" / "feed").symlink_to(dated / "feed")
    assert directory(mounted)(SecretRef(scope="firm", name="feed", purpose="erp")).reveal() == (
        "rotated"
    )


def test_a_file_keeps_its_line_endings_but_one_trailing_newline(mounted):
    (mounted / "firm" / "crlf").write_bytes(b"part\rsecret\r\nend\r\n")
    ref = SecretRef(scope="firm", name="crlf", purpose="erp")
    assert directory(mounted)(ref).reveal() == "part\rsecret\r\nend\r"


def test_each_scope_is_served_by_its_own_store(monkeypatch, mounted):
    monkeypatch.setenv("EFFECTIVE_BANK_FEED", "from the environment")
    routed = by_scope(
        {"firm": directory(mounted), "bank": environ({"feed": "EFFECTIVE_BANK_FEED"})}
    )
    bank = SecretRef(scope="bank", name="feed", purpose="statements")
    assert (routed(REF).reveal(), routed(bank).reveal()) == (CANARY, "from the environment")
    with pytest.raises(Unresolved):
        routed(SecretRef(scope="payroll", name="feed", purpose="pay"))


def test_a_config_chooses_the_store_for_each_scope(mounted):
    config = given("stores.firm", {"kind": "directory", "at": str(mounted)})
    stores = resolve(config, SecretStores)
    assert stores.stores == {"firm": DirectoryStore(kind="directory", at=str(mounted))}
    assert provider(stores)(REF).reveal() == CANARY


class Books:
    """The outside service, which checks the credential it is sent."""

    def __init__(self) -> None:
        self.posted: list[int] = []

    def run(self, op: DomainOp[Any], credentials: Any) -> Any:
        match op:
            case CallTool(name="post", args={"amount": amount}):
                secret: Secret = credentials(REF)
                assert secret.reveal() == CANARY
                self.posted.append(amount)
                return {"posted": amount}


class Adapter:
    def __init__(self, credentials: Any, books: Books) -> None:
        self.credentials, self.books = credentials, books

    def run(self, op: DomainOp[Any]) -> Any:
        return self.books.run(op, self.credentials)


def posting(amount: int) -> CallTool:
    return CallTool(name="post", args={"amount": amount}, result_schema=dict)


def post() -> Effect[Any]:
    return [(yield from step("post", posting(30))), (yield from step("again", posting(5)))]


@pytest.mark.spine
def test_one_run_through_two_stores_writes_one_tape(monkeypatch, mounted, tmp_path, sqlite_app):
    """The store config stays with the host, so the run's tape, the checkpoints SQLite keeps,
    reads the same through either store, and holds no credential."""
    monkeypatch.setenv("EFFECTIVE_ODOO_PASSWORD", CANARY)
    configs = {
        "environ": given("stores.firm", {"kind": "environ", "variables": VARIABLES}),
        "directory": given("stores.firm", {"kind": "directory", "at": str(mounted)}),
    }
    tapes, books = [], []
    for kind, config in configs.items():
        app, held = sqlite_app(str(tmp_path / f"{kind}.db")), Books()
        credentials = provider(resolve(config, SecretStores))

        @app.register_task("post")
        def task(params: dict[str, Any], ctx: Any, credentials=credentials, held=held) -> Any:
            return DurableHandler(ctx, Adapter(credentials, held)).run(post)

        task_id = app.spawn("post", {})
        done = app.run_until_result(task_id)
        assert done is not None
        assert (done.state, done.result) == ("completed", [{"posted": 30}, {"posted": 5}])
        tapes.append(read_sqlite_conn(app.conn, task_id))
        books.append(held.posted)
        app.close()
    assert tapes[0] == tapes[1]
    # the governance record of an ungoverned run holds `None`, ahead of the two postings
    assert [checkpoint.state for checkpoint in tapes[0]] == [None, {"posted": 30}, {"posted": 5}]
    assert books == [[30, 5], [30, 5]]
    written = b"".join(path.read_bytes() for path in tmp_path.glob("*.db*"))
    assert CANARY.encode() not in written
