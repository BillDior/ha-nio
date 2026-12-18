import secrets
import sys
import types
import unittest
from urllib.parse import parse_qsl

from test_history_adapter import ns, source_classes
from test_orders_adapter import Response

package = types.ModuleType("nio_pin_adapter_test")
package.__path__ = []
sys.modules[package.__name__] = package
helper = types.ModuleType(package.__name__ + ".pin_crypto")
helper.encrypt_pin = lambda pin, public: "synthetic-ciphertext"
sys.modules[helper.__name__] = helper
namespace = {**ns, "__package__": package.__name__, "secrets": secrets}
source_classes("api.py", {"NioApiClient"}, namespace)


class Session:
    def __init__(self, final=None):
        self.calls = []
        self.final = final or {"result_code": "success", "data": {"ticket": "not-returned"}}

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return Response({"result_code": "success", "data": {"key_id": "synthetic-key", "key": "synthetic-public"}})

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return Response(self.final)


def client(session):
    return namespace["NioApiClient"](session, token="synthetic", vehicle_id="own",
        query="app_id=10001&app_ver=6.4.0&device_id=same&timestamp=1&field=soc",
        sign_secret="synthetic-secret", user_agent="synthetic-agent")


class PinAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_pin_only_ciphertext_is_sent(self):
        session = Session()
        api = client(session)
        result = await api.async_verify_pin("123456")
        self.assertTrue(result["verified"])
        self.assertEqual(result["response_fields"], ["ticket"])
        self.assertNotIn("not-returned", str(result))
        self.assertEqual([call[0] for call in session.calls], ["GET", "POST"])
        form = dict(parse_qsl(session.calls[1][2]["data"]))
        self.assertEqual(form, {"key_id": "synthetic-key", "pin_code": "synthetic-ciphertext"})
        self.assertNotIn("123456", str(session.calls))
        self.assertNotIn("Host", session.calls[0][2]["headers"])
        with self.assertRaises(namespace["NioApiError"]):
            await api.async_verify_pin("123456")
        self.assertEqual(len(session.calls), 2)

    async def test_invalid_request_is_not_inferred_to_be_wrong_pin(self):
        session = Session({"result_code": "invalid_request"})
        api = client(session)
        with self.assertRaises(namespace["NioAuthError"]) as error:
            await api.async_verify_pin("123456")
        self.assertIn("invalid_request", str(error.exception))
        with self.assertRaises(namespace["NioApiError"]):
            await api.async_verify_pin("123456")
        self.assertEqual(len(session.calls), 2)

    async def test_invalid_pin_never_makes_a_request(self):
        session = Session()
        api = client(session)
        for pin in ("", "12345", "abcdef", "１２３４５６"):
            with self.assertRaises(namespace["NioApiError"]):
                await api.async_verify_pin(pin)
        self.assertEqual(session.calls, [])

    async def test_risk_blocks_followup_network(self):
        session = Session({"result_code": "captcha_required"})
        api = client(session)
        with self.assertRaises(namespace["NioRateLimitError"]):
            await api.async_verify_pin("123456")
        with self.assertRaises(namespace["NioRateLimitError"]):
            await api.async_get_status()
        self.assertEqual(len(session.calls), 2)


if __name__ == "__main__":
    unittest.main()
