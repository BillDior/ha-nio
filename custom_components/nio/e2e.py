"""E2E command signing with the registered digital-key certificate."""

from __future__ import annotations

import base64

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec


class E2eSigner:
    """Signs vehicle command payloads with the digital-key EC private key."""

    def __init__(self, cert_pem: str, key_pem: str) -> None:
        cert = x509.load_pem_x509_certificate(cert_pem.encode("ascii"))
        self.cert_sid = format(cert.serial_number, "x")
        key = serialization.load_pem_private_key(key_pem.encode("ascii"), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError("The digital-key private key must be an EC key")
        self._key = key

    def sign(self, data: str) -> str:
        signature = self._key.sign(data.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
        return base64.b64encode(signature).decode("ascii")