"""Kalshi API request signing.

Kalshi authenticates each request with an RSA-PSS (SHA-256) signature over
``timestamp_ms + METHOD + path``, where ``path`` is the full URL path without
the query string.
"""

from __future__ import annotations

import base64
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa


def load_private_key(pem: bytes) -> rsa.RSAPrivateKey:
    """Parse an unencrypted PEM-encoded RSA private key.

    Args:
        pem: The PEM file contents.

    Returns:
        The loaded RSA private key.

    Raises:
        TypeError: If the key is not an RSA key.
        ValueError: If the PEM cannot be parsed.
    """
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise TypeError("Kalshi API keys are RSA private keys")
    return key


def sign(key: rsa.RSAPrivateKey, timestamp_ms: int, method: str, path: str) -> str:
    """Sign one request.

    Args:
        key: The account's RSA private key.
        timestamp_ms: Request timestamp in milliseconds since the epoch.
        method: HTTP method; case-insensitive.
        path: Full URL path. Any query string is stripped before signing.

    Returns:
        The base64-encoded signature.
    """
    path = path.split("?", 1)[0]
    msg = f"{timestamp_ms}{method.upper()}{path}".encode()
    sig = key.sign(
        msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
        hashes.SHA256(),
    )
    return base64.b64encode(sig).decode()


def auth_headers(key_id: str, key: rsa.RSAPrivateKey, method: str, path: str) -> dict[str, str]:
    """Build the three Kalshi authentication headers for a request made now.

    Args:
        key_id: The API key id shown in the Kalshi account settings.
        key: The matching RSA private key.
        method: HTTP method.
        path: Full URL path, e.g. ``/trade-api/v2/portfolio/balance``.

    Returns:
        Header name to value mapping.
    """
    ts = int(time.time() * 1000)
    return {
        "KALSHI-ACCESS-KEY": key_id,
        "KALSHI-ACCESS-TIMESTAMP": str(ts),
        "KALSHI-ACCESS-SIGNATURE": sign(key, ts, method, path),
    }
