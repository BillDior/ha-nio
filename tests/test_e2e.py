import base64
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from e2e import E2eSigner


def make_pair():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-dk")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(0x1234ABCD)
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=365))
            .sign(key, hashes.SHA256()))
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return key, cert_pem, key_pem


class E2eTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key, cls.cert_pem, cls.key_pem = make_pair()

    def test_cert_sid_is_lowercase_hex_serial(self):
        signer = E2eSigner(self.cert_pem, self.key_pem)
        self.assertEqual(signer.cert_sid, format(0x1234ABCD, "x"))

    def test_signature_verifies_with_certificate_public_key(self):
        signer = E2eSigner(self.cert_pem, self.key_pem)
        data = "vehicle123:rvs_set_doorlock|1|1797585000000"
        raw = base64.b64decode(signer.sign(data), validate=True)
        self.key.public_key().verify(raw, data.encode(), ec.ECDSA(hashes.SHA256()))

    def test_signatures_are_randomized(self):
        signer = E2eSigner(self.cert_pem, self.key_pem)
        self.assertNotEqual(signer.sign("abc"), signer.sign("abc"))

    def test_rsa_key_is_rejected(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        rsa_pem = rsa_key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        with self.assertRaises(ValueError):
            E2eSigner(self.cert_pem, rsa_pem)


if __name__ == "__main__":
    unittest.main()