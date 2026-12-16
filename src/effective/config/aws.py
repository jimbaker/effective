"""AWS Secrets Manager as a credential store, the `aws-secrets-manager` kind in
`effective.config.stores`; it needs the `aws` extra.

    credentials = by_scope({
        "graph": secrets_manager({"cert": "prod/graph-cert"}, client=default_client("us-east-1")),
        "openai": dotenv(".env", {"key": "OPENAI_API_KEY"}),
    })

It holds `SecretRef(scope, name, ...)` as the current version of the secret it names for `name`,
read at each call, as its `SecretString` with one trailing newline dropped. A binary credential is
stored as base64 text in the `SecretString`, and its caller decodes it, as in Google Cloud's.

`default_client` signs in as AWS's tools do (the environment, the shared config and credentials
files, then the host's role), when the first secret is read.

A secret the store does not name, one AWS does not hold (`ResourceNotFoundException`), and one
stored only as `SecretBinary` raise `Unresolved`, which carries no exception from the read. Other
failures, such as a refused read, propagate as botocore's `ClientError`.
"""

from collections.abc import Callable, Mapping
from typing import Any

try:
    import botocore.session
    from botocore.exceptions import ClientError
except ImportError as missing:
    raise ImportError("effective.config.aws needs the aws extra: effective[aws]") from missing

from effective.config.secrets import Credentials, Secret, SecretRef
from effective.config.stores import Unresolved

STORE = "AWS Secrets Manager"
NOT_FOUND = "ResourceNotFoundException"


def secrets_manager(secrets: Mapping[str, str], *, client: Callable[[], Any]) -> Credentials:
    """The store that reads, at each call, the current version of the secret `secrets` names
    for a reference's name, through the client `client` makes when the first secret is read."""
    named = dict(secrets)
    made: list[Any] = []

    def resolved(ref: SecretRef) -> Secret:
        if (secret := named.get(ref.name)) is None:
            raise Unresolved(ref, STORE)
        if not made:
            made.append(client())
        answered: Mapping[str, Any] = {}
        try:
            answered = made[0].get_secret_value(SecretId=secret)
        except ClientError as refused:
            if refused.response.get("Error", {}).get("Code") != NOT_FOUND:
                raise
        if not (value := (answered.get("SecretString") or "").removesuffix("\n")):
            raise Unresolved(ref, STORE)
        return Secret(ref, value)

    return resolved


def default_client(region: str | None = None) -> Callable[[], Any]:
    """A Secrets Manager client in `region`, or the region AWS's configuration names, signed in
    as AWS's tools do."""
    return lambda: botocore.session.get_session().create_client(
        "secretsmanager", region_name=region
    )
