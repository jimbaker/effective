"""The Odoo transport resolves its password per call, through a `SecretRef`, and a refusal names
the operation and the fault's code, never the server's text, which may echo what it was sent.

The server here is a stand-in for Odoo's XML-RPC API on a local port: `authenticate` and
`execute_kw`, each checking the password it receives."""

import http.client
import threading
import traceback
import xmlrpc.client
from collections.abc import Iterator
from typing import Any
from xmlrpc.server import SimpleXMLRPCRequestHandler, SimpleXMLRPCServer

import pytest
from _odoo import environ_credentials

from effective.config.secrets import Secret, SecretRef
from examples.agentfirm.erp.odoo import ODOO_PASSWORD, XmlRpc
from examples.agentfirm.erp.port import Unknown

CANARY = "canary-51c0de"
AUTHENTICATED: list[bool] = []


class Paths(SimpleXMLRPCRequestHandler):
    rpc_paths = ("/xmlrpc/2/common", "/xmlrpc/2/object")


@pytest.fixture
def odoo() -> Iterator[str]:
    AUTHENTICATED.clear()
    server = SimpleXMLRPCServer(("127.0.0.1", 0), Paths, logRequests=False, allow_none=True)

    def authenticate(db: str, user: str, password: str, context: dict) -> int | bool:
        AUTHENTICATED.append(password == CANARY)
        return 2 if password == CANARY else False

    def execute_kw(db, uid, password, model, method, args, kwargs):
        if uid != 2:
            raise xmlrpc.client.Fault(4, "no such user")
        if password != CANARY:
            raise xmlrpc.client.Fault(3, f"Access Denied: {password!r} is not the password")
        if method == "fail":
            raise xmlrpc.client.Fault(2, f"ValueError: cannot read {password}")
        if method == "spell":
            raise xmlrpc.client.Fault(f"odd code {password}", "and its text")  # ty: ignore[invalid-argument-type]
        return [uid, model, method]

    server.register_function(authenticate)  # ty: ignore[invalid-argument-type]
    server.register_function(execute_kw)  # ty: ignore[invalid-argument-type]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


class Counted:
    """A provider that counts what it is asked, holding `password`."""

    def __init__(self, password: str) -> None:
        self.password, self.asked = password, 0

    def __call__(self, ref: SecretRef) -> Secret:
        self.asked += 1
        return Secret(ref, self.password)


def test_the_transport_resolves_its_password_at_each_call_and_never_before(odoo):
    provider = Counted(CANARY)
    transport = XmlRpc(odoo, "db", "admin", provider)
    assert provider.asked == 0
    assert transport.call("res.partner", "search", []) == [2, "res.partner", "search"]
    transport.call("res.partner", "read", [])
    assert provider.asked >= 2


@pytest.mark.parametrize(
    ("password", "method", "code"),
    [
        ("wrong", "search", "not authenticated"),
        ("wrong-" + CANARY, "search", "not authenticated"),
        (CANARY, "fail", "2"),
        (CANARY, "spell", "malformed fault"),
    ],
)
def test_a_refusal_names_the_operation_and_the_fault_code_only(odoo, password, method, code):
    transport = XmlRpc(odoo, "db", "admin", Counted(password))
    with pytest.raises(Unknown) as refused:
        transport.call("res.partner", method, [])
    told = "".join(traceback.format_exception(refused.value, chain=True))
    assert str(refused.value) == f"res.partner.{method}: {code}"
    assert (refused.value.__cause__, refused.value.__context__) == (None, None)
    assert CANARY not in told
    assert password not in told


class Garbled:
    """A server whose HTTP status line carries what it was sent."""

    def authenticate(self, *args: Any) -> int:
        return 2

    def execute_kw(self, db: str, uid: int, password: str, *args: Any) -> Any:
        raise http.client.BadStatusLine(password)


def test_a_garbled_response_is_named_by_its_type(odoo):
    transport = XmlRpc(odoo, "db", "admin", Counted(CANARY))
    transport.common = transport.models = Garbled()  # ty: ignore[invalid-assignment]
    with pytest.raises(Unknown) as refused:
        transport.call("res.partner", "search", [])
    assert str(refused.value) == "res.partner.search: BadStatusLine"
    assert CANARY not in "".join(traceback.format_exception(refused.value, chain=True))


def test_a_failed_login_is_tried_again_and_a_good_one_once(odoo):
    provider = Counted("wrong")
    transport = XmlRpc(odoo, "db", "admin", provider)
    with pytest.raises(Unknown, match="not authenticated"):
        transport.call("res.partner", "search", [])
    provider.password = CANARY
    transport.call("res.partner", "search", [])
    transport.call("res.partner", "read", [])
    assert AUTHENTICATED == [False, True]


def test_the_transport_keeps_no_password(odoo):
    transport = XmlRpc(odoo, "db", "admin", Counted(CANARY))
    transport.call("res.partner", "search", [])
    assert CANARY not in repr(vars(transport))


def test_the_environment_supplies_the_odoo_password(monkeypatch):
    monkeypatch.setenv("EFFECTIVE_ODOO_PASSWORD", CANARY)
    secret = environ_credentials(ODOO_PASSWORD)
    assert (secret.reveal(), repr(secret)) == (CANARY, "Secret(firm/odoo)")


def test_the_environment_holds_no_other_credential():
    with pytest.raises(LookupError):
        environ_credentials(SecretRef(scope="firm", name="bank", purpose="erp"))
