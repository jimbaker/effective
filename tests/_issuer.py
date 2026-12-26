"""An OpenID Connect issuer a test stands in for, through `httpx2.MockTransport`."""

import time
from typing import Any
from urllib.parse import parse_qs

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

ISSUER = "https://issuer.example/tenant/v2.0"
CLIENT = "firm-client"

SIGNING = {"kid": "k1", "use": "sig"}
"""How the issuer publishes its signing key."""


class Issuer:
    """An OpenID Connect issuer in a test: discovery, its keys, and a token endpoint that redeems
    the codes `code_for` hands out, each for the claims it was given."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.published: list[tuple[Any, dict[str, Any]]] | None = [(self.key, SIGNING)]
        """Each key the issuer publishes, with the JWK fields it publishes it under; `None`
        while its keys cannot be read."""
        self.codes: dict[str, dict[str, Any]] = {}
        self.redeemed: list[dict[str, list[str]]] = []
        self.key_reads = 0
        self.extra_keys: list[dict[str, Any]] = []
        """Keys the issuer publishes as given, of a kind `published` does not make."""

    def token(self, key: Any = None, kid: str | None = "k1", **claims: Any) -> str:
        """A token the issuer signs, for the deployment's client, in date, naming a verified
        subject, with `claims` over those defaults; a claim given as `None` is left out."""
        now = int(time.time())
        claimed = {
            "iss": ISSUER,
            "aud": CLIENT,
            "sub": "subject-1",
            "iat": now,
            "exp": now + 300,
            "email_verified": True,
            **claims,
        }
        body = {name: value for name, value in claimed.items() if value is not None}
        headers = {} if kid is None else {"kid": kid}
        return jwt.encode(body, key or self.key, algorithm="RS256", headers=headers)

    def code_for(self, **claims: Any) -> str:
        code = f"code-{len(self.codes)}"
        self.codes[code] = claims
        return code

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        match request.method, request.url.path:
            case "GET", "/tenant/v2.0/.well-known/openid-configuration":
                return httpx2.Response(
                    200,
                    json={
                        "issuer": ISSUER,
                        "authorization_endpoint": "https://issuer.example/authorize",
                        "token_endpoint": "https://issuer.example/token",
                        "jwks_uri": "https://issuer.example/keys",
                    },
                )
            case "GET", "/keys":
                self.key_reads += 1
                if self.published is None:
                    return httpx2.Response(503)
                keys = [
                    {**RSAAlgorithm.to_jwk(key.public_key(), as_dict=True), **fields}
                    for key, fields in self.published
                ] + self.extra_keys
                return httpx2.Response(200, json={"keys": keys})
            case "POST", "/token":
                form = parse_qs(request.content.decode())
                self.redeemed.append(form)
                claims = self.codes.pop(form["code"][0], None)
                if claims is None:
                    return httpx2.Response(400, json={"error": "invalid_grant"})
                return httpx2.Response(200, json={"id_token": self.token(**claims)})
            case _:
                return httpx2.Response(404)
