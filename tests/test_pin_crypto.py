import base64
import sys
import unittest
from pathlib import Path

from Crypto.Cipher import PKCS1_OAEP
from Crypto.Hash import SHA3_256, SHA256
from Crypto.PublicKey import RSA

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from pin_crypto import encrypt_pin, hash_pin

# Outputs observed from the official client for synthetic PINs (all ten leading digits).
APP_HASH_FIXTURES = {
    "023456": "0ec427e64a3126f17c163dcedfb73c65a07118228ebf7feb99249fab0c068523",
    "123456": "11024c896aff3c669f0cde404e30bfe73710c3d66081d76ecc8576c455d3c3e7",
    "223456": "1733de74abb99b11f83d4c1b15d320e9be3ee640abc5ad30cf341ff05af66224",
    "323456": "6b98e6e0435f99d987f9b993042238f392479c1ddb6be2868a5233281cb7bcfd",
    "423456": "9c9a894936c9b2810c2f616ea88c183bcc46d014f2034a81b0989b6fc26db902",
    "523456": "c5f04f8b70d591c1964e928cd95d0d41b82fe7fa79a2e311e1cf24349c0ce3d1",
    "623456": "aaea8e195db45a45a196c5fc9aa21b5982d0f4c3b8cedf298e1bee5522935dde",
    "723456": "7c8beef211171941012c8167454dfd79c4eb839604f447f9188d42595f99b050",
    "823456": "ffef1e0aedf780569fef4301eb09eaea9e852fd8820ae828257df3ce006cd7f0",
    "923456": "dd5a7b70c7675dcf161d0195480bd152a3b9c6553002be15a566b443b76639cd",
}


class PinCryptoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.private = RSA.generate(2048)
        cls.public = base64.urlsafe_b64encode(cls.private.public_key().export_key(format="DER")).decode()

    def test_hash_matches_official_client_for_all_leading_digits(self):
        for pin, expected in APP_HASH_FIXTURES.items():
            self.assertEqual(hash_pin(pin), expected)

    def test_exact_sha3_oaep_and_urlsafe_encoding(self):
        encoded = encrypt_pin("123456", self.public)
        raw = base64.b64decode(encoded, altchars=b"-_", validate=True)
        self.assertEqual(len(raw), 256)
        decryptor = PKCS1_OAEP.new(self.private, hashAlgo=SHA3_256,
            mgfunc=lambda seed, length: PKCS1_OAEP.MGF1(seed, length, SHA256), label=b"")
        self.assertEqual(decryptor.decrypt(raw), hash_pin("123456").encode("ascii"))
        self.assertEqual(base64.urlsafe_b64encode(raw).decode(), encoded)

    def test_oaep_is_randomized(self):
        self.assertNotEqual(encrypt_pin("123456", self.public), encrypt_pin("123456", self.public))

    def test_wrong_digest_does_not_decrypt(self):
        raw = base64.urlsafe_b64decode(encrypt_pin("123456", self.public))
        with self.assertRaises(ValueError):
            PKCS1_OAEP.new(self.private, hashAlgo=SHA256).decrypt(raw)

    def test_invalid_pin_and_key_are_rejected(self):
        for pin in ("", "12345", "1234567", "abcdef", "１２３４５６"):
            with self.assertRaises(ValueError):
                encrypt_pin(pin, self.public)
        for public in ("not-base64", base64.urlsafe_b64encode(b"not-a-key").decode(),
            base64.urlsafe_b64encode(self.private.export_key(format="DER")).decode()):
            with self.assertRaises(ValueError):
                encrypt_pin("123456", public)


if __name__ == "__main__":
    unittest.main()
