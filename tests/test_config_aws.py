"""AWS Secrets Manager as a credential store: a secret read at its current version through a
client made when the first secret is read, and composed with the other stores by scope."""

import pytest
from botocore.exceptions import ClientError

from effective.config.aws import secrets_manager
from effective.config.secrets import SecretRef
from effective.config.stores import Unresolved, by_scope, environ


class SecretsManager:
    """AWS Secrets Manager's `GetSecretValue`, over the secrets it holds by id."""

    def __init__(self, held: dict[str, dict]) -> None:
        self.held, self.asked = held, []

    def get_secret_value(self, *, SecretId: str) -> dict:
        self.asked.append(SecretId)
        if SecretId == "refused":
            raise ClientError({"Error": {"Code": "AccessDeniedException"}}, "GetSecretValue")
        if SecretId not in self.held:
            raise ClientError({"Error": {"Code": "ResourceNotFoundException"}}, "GetSecretValue")
        return self.held[SecretId]


def ref(name: str, scope: str = "graph") -> SecretRef:
    return SecretRef(scope=scope, name=name, purpose="a test")


def test_a_secret_is_read_through_a_client_made_when_the_first_is_read():
    service, made = SecretsManager({"prod/cert": {"SecretString": "MIIK...\n"}}), []

    def client():
        made.append(True)
        return service

    store = secrets_manager({"cert": "prod/cert"}, client=client)
    assert made == []
    assert (store(ref("cert")).reveal(), store(ref("cert")).reveal()) == ("MIIK...", "MIIK...")
    assert (made, service.asked) == ([True], ["prod/cert", "prod/cert"])


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("names", "held"),
    [
        ({}, {"prod/cert": {"SecretString": "x"}}),
        ({"cert": "prod/cert"}, {}),
        ({"cert": "prod/cert"}, {"prod/cert": {"SecretBinary": b"\x00"}}),
        ({"cert": "prod/cert"}, {"prod/cert": {"SecretString": "\n"}}),
    ],
    ids=["unnamed", "absent", "binary only", "nothing but a newline"],
)
def test_a_secret_the_store_cannot_give_is_unresolved_and_carries_no_cause(names, held):
    store = secrets_manager(names, client=lambda: SecretsManager(held))
    with pytest.raises(Unresolved) as raised:
        store(ref("cert"))
    assert (raised.value.__context__, raised.value.__cause__) == (None, None)


def test_a_refused_read_raises_as_aws_does():
    store = secrets_manager({"cert": "refused"}, client=lambda: SecretsManager({}))
    with pytest.raises(ClientError, match="AccessDenied"):
        store(ref("cert"))


def test_a_host_composes_secrets_manager_with_the_other_stores_by_scope(monkeypatch):
    monkeypatch.setenv("EFFECTIVE_OPENAI", "from the environment")
    held = {"prod/cert": {"SecretString": "from Secrets Manager"}}
    credentials = by_scope(
        {
            "graph": secrets_manager({"cert": "prod/cert"}, client=lambda: SecretsManager(held)),
            "openai": environ({"key": "EFFECTIVE_OPENAI"}),
        }
    )
    assert credentials(ref("cert")).reveal() == "from Secrets Manager"
    assert credentials(ref("key", "openai")).reveal() == "from the environment"


def test_the_default_client_is_secrets_manager_in_the_region_named(monkeypatch):
    import botocore.session

    from effective.config.aws import default_client

    asked = []

    class Session:
        def create_client(self, service, *, region_name):
            asked.append((service, region_name))
            return "a client"

    monkeypatch.setattr(botocore.session, "get_session", Session)
    client = default_client("eu-west-1")
    assert asked == []
    assert (client(), asked) == ("a client", [("secretsmanager", "eu-west-1")])
