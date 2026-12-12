"""Generated RSA keys and tokens shaped like Cloudflare Access application tokens."""

from __future__ import annotations

import json
import time

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

TEAM = "myteam.cloudflareaccess.com"
AUD = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"
ISSUER = f"https://{TEAM}"
HOST = "habits.mytest.org"


class KeyPair:
    def __init__(self, kid: str) -> None:
        self.kid = kid
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.pem = self.private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        self.public_pem = self.private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )

    def jwk(self) -> dict:
        d = json.loads(RSAAlgorithm.to_jwk(self.private.public_key()))
        d.update(kid=self.kid, alg="RS256", use="sig")
        return d


class FakeJwks:
    """A controllable certs endpoint: counts fetches, can rotate keys or fail."""

    def __init__(self, *keys: KeyPair) -> None:
        self.keys = list(keys)
        self.fetches = 0
        self.fail = False

    def __call__(self) -> dict:
        self.fetches += 1
        if self.fail:
            raise ConnectionError("certs endpoint unreachable")
        return {"keys": [k.jwk() for k in self.keys]}


def claims(email="ala@test.local", sub="user-sub-1", **over) -> dict:
    now = int(time.time())
    base = {
        "aud": [AUD],
        "email": email,
        "exp": now + 600,
        "iat": now - 5,
        "nbf": now - 5,
        "iss": ISSUER,
        "type": "app",
        "sub": sub,
        "identity_nonce": "n",
        "country": "PL",
    }
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def token(
    key: KeyPair, payload: dict | None = None, headers: dict | None = None, alg="RS256", secret=None
) -> str:
    h = {"kid": key.kid}
    h.update(headers or {})
    return jwt.encode(
        payload or claims(), secret if secret is not None else key.pem, algorithm=alg, headers=h
    )


def forged_hs256(secret: bytes, payload: dict, kid: str) -> str:
    """What an attacker would send in an algorithm-confusion attempt: HMAC with the *public*
    key as secret. Built by hand because PyJWT itself refuses to create such a token."""
    import base64
    import hashlib
    import hmac

    def b64(data: bytes) -> bytes:
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}).encode())
    body = b64(json.dumps(payload).encode())
    sig = b64(hmac.new(secret, head + b"." + body, hashlib.sha256).digest())
    return (head + b"." + body + b"." + sig).decode()
