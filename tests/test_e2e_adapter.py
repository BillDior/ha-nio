import sys
import types
import unittest
from urllib.parse import parse_qsl

from test_history_adapter import ns, source_classes
from test_orders_adapter import Response

package = types.ModuleType("nio_e2e_adapter_test")
package.__path__ = []
sys.modules[package.__name__] = package
namespace = {**ns, "__package__": package.__name__}
source_classes("api.py", {"NioApiClient"}, namespace)


class Session:
    def __init__(self):
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return Response({"result_code": "success", "data": {"command_id": "cmd", "status": "running"}})


class Signer:
    cert_sid = "abcd1234"

    def __init__(self):
        self.signed = []

    def sign(self, data):
        self.signed.append(data)
        return "c3ludGhldGlj"


def client(session, signer=None):
    return namespace["NioApiClient"](session, token="synthetic", vehicle_id="own",
        query="app_id=10001&app_ver=6.4.0&device_id=same&timestamp=1&field=soc",
        sign_secret="synthetic-secret", user_agent="synthetic-agent", e2e_signer=signer)


class E2eAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_lock_without_signer_never_sends(self):
        session = Session()
        api = client(session)
        with self.assertRaises(namespace["NioApiError"]):
            await api.async_send_control("lock")
        self.assertEqual(session.calls, [])

    async def test_lock_with_signer_sends_e2e_fields_once(self):
        session = Session()
        signer = Signer()
        api = client(session, signer)
        result = await api.async_send_control("lock")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["vehicle_status"], "running")
        self.assertEqual(len(session.calls), 1)
        url = session.calls[0][1]
        self.assertTrue(url.startswith("https://icar.nio.com:4430/api/1/vehicle/own/command/lock_doors?"))
        form = dict(parse_qsl(session.calls[0][2]["data"]))
        self.assertEqual(form["cert_sid"], "abcd1234")
        self.assertEqual(form["sig_val"], "c3ludGhldGlj")
        self.assertEqual(form["operation_confirmed"], "true")
        self.assertEqual(session.calls[0][2]["headers"]["X-E2e-Signature-Enable"], "true")
        self.assertEqual(len(signer.signed), 1)
        self.assertTrue(signer.signed[0].startswith("own:rvs_set_doorlock|1|"))
        self.assertEqual(signer.signed[0].split("|")[2], form["start_time"])
        with self.assertRaises(namespace["NioApiError"]):
            await api.async_send_control("lock")
        self.assertEqual(len(session.calls), 1)

    async def test_findme_does_not_require_signer(self):
        session = Session()
        api = client(session)
        result = await api.async_send_control("findme")
        self.assertEqual(result["status"], "accepted")
        form = dict(parse_qsl(session.calls[0][2]["data"]))
        self.assertNotIn("sig_val", form)

    async def test_unlock_without_pin_never_sends(self):
        session = Session()
        api = client(session, Signer())
        with self.assertRaises(namespace["NioApiError"]):
            await api.async_send_control("unlock")
        self.assertEqual(session.calls, [])

    async def test_unlock_with_pin_includes_encrypted_fields(self):
        session = Session()
        signer = Signer()
        api = client(session, signer)

        async def fake_pin(pin):
            assert pin == "123456"
            return "synthetic-key-id", "synthetic-cipher"

        api._async_encrypted_pin = fake_pin
        result = await api.async_send_control("unlock", pin="123456")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0][1].startswith("https://icar.nio.com:4430/api/1/vehicle/own/command/unlock_all_doors?"))
        form = dict(parse_qsl(session.calls[0][2]["data"]))
        self.assertEqual(form["key_id"], "synthetic-key-id")
        self.assertEqual(form["pin_code"], "synthetic-cipher")
        self.assertEqual(form["operation_confirmed"], "true")
        self.assertEqual(form["cert_sid"], "abcd1234")
        self.assertTrue(signer.signed[0].startswith("own:rvs_set_doorlock|0|"))

    async def test_unlock_start_with_pin_uses_unlock_immo_and_pin_bound_key(self):
        session = Session()
        signer = Signer()
        api = client(session, signer)

        async def fake_pin(pin):
            assert pin == "123456"
            return "synthetic-key-id", "synthetic-cipher"

        api._async_encrypted_pin = fake_pin
        result = await api.async_send_control("unlock_start", pin="123456")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0][1].startswith(
            "https://icar.nio.com:4430/api/1/vehicle/own/command/unlock_immo?"
        ))
        form = dict(parse_qsl(session.calls[0][2]["data"]))
        self.assertEqual(form["pin_code_key_id"], "synthetic-key-id")
        self.assertNotIn("key_id", form)
        self.assertEqual(form["pin_code"], "synthetic-cipher")
        self.assertEqual(form["operation_confirmed"], "true")
        self.assertEqual(form["cert_sid"], "abcd1234")
        self.assertEqual(session.calls[0][2]["headers"]["X-E2e-Signature-Enable"], "true")
        self.assertTrue(signer.signed[0].startswith("own:rvs_set_doorlock|0|"))


if __name__ == "__main__":
    unittest.main()
