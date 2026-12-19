"""Request signing."""

import base64

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from edgewise.auth import auth_headers, load_private_key, sign


def _verify(key, sig: str, msg: bytes) -> None:
    key.public_key().verify(
        base64.b64decode(sig), msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256(),
    )


def test_signature_verifies_and_ignores_query(rsa_key):
    """The signature covers timestamp, upper-cased method and path without the query."""
    sig = sign(rsa_key, 123, "get", "/trade-api/v2/markets?limit=5")
    _verify(rsa_key, sig, b"123GET/trade-api/v2/markets")


def test_headers_carry_key_id_and_timestamp(rsa_key):
    """All three headers are present and the signature matches the timestamp."""
    h = auth_headers("kid", rsa_key, "POST", "/trade-api/v2/portfolio/events/orders")
    assert h["KALSHI-ACCESS-KEY"] == "kid"
    _verify(rsa_key, h["KALSHI-ACCESS-SIGNATURE"], f"{h['KALSHI-ACCESS-TIMESTAMP']}POST/trade-api/v2/portfolio/events/orders".encode())


def test_load_private_key_roundtrip(pem):
    """A PKCS#8 PEM loads as an RSA key."""
    assert load_private_key(pem).key_size == 2048
