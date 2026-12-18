import base64
import re

from Crypto.Cipher import PKCS1_OAEP
from Crypto.Hash import SHA3_256, SHA256
from Crypto.PublicKey import RSA

# Salt table recovered from the official client; the salt index is the first
# PIN character modulo the table length (verified against the app for all digits).
PIN_SALTS = (
    "2976ae25f6b04f719f351e2fd890fa50", "ed8abe8d1fc3456a8a1e366151c2a6b7",
    "6b10b3f89d1c4bfa8199ff3f74aa2887", "a76d51834a4f4609a38d1a0f5e3d6465",
    "e6be849e07c64511a17b777743021af3", "3edb5e23e8b34f848af4888feb169e9b",
    "c527b8e5816346c6a586e7ea9db27fa5", "bb719cd4f60d4567a19103187e855b30",
    "85c9ff17d6cf46bbbea8e8671d25a944", "9341dc8b84bb422598a890273a28fe09",
)


def hash_pin(pin: str) -> str:
    salt = PIN_SALTS[abs(ord(pin[0]) % len(PIN_SALTS))]
    return SHA3_256.new((pin + salt).encode("ascii")).hexdigest()


def encrypt_pin(pin: str, encoded_public_key: str) -> str:
    if not re.fullmatch(r"[0-9]{6}", pin):
        raise ValueError("A six-digit ASCII service PIN is required")
    encoded = encoded_public_key.encode("ascii")
    der = base64.b64decode(encoded, altchars=b"-_", validate=True)
    public_key = RSA.import_key(der)
    if public_key.has_private() or public_key.size_in_bits() < 2048:
        raise ValueError("The server must provide an RSA public key of at least 2048 bits")
    cipher = PKCS1_OAEP.new(public_key, hashAlgo=SHA3_256,
        mgfunc=lambda seed, length: PKCS1_OAEP.MGF1(seed, length, SHA256), label=b"")
    return base64.urlsafe_b64encode(cipher.encrypt(hash_pin(pin).encode("ascii"))).decode("ascii")
