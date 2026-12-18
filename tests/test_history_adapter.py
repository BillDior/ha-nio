import unittest
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace

from test_account import PROFILE, QUERY
from test_history import point, BASE
from test_orders_adapter import namespace, source_classes, Response, Session, Base, Store
from nio_core.account import account_request, token_data
from nio_core.checkin import checkin_data
from nio_core.controls import E2E_OPERATIONS, PIN_REQUIRED_ACTIONS, control_request, control_response, e2e_sign_data
from nio_core.history import (
    MAX_JOURNEYS, MAX_POINTS, append_point, daily_history, telemetry_point, normalize_journey,
    merge_journey, history_summary, driving_segments,
)
from nio_core.signing import compute_signature, resign_query

ns = namespace.copy()
ns.update({"account_request": account_request, "token_data": token_data, "checkin_data": checkin_data,
           "compute_signature": compute_signature, "resign_query": resign_query,
           "control_request": control_request, "control_response": control_response,
           "E2E_OPERATIONS": E2E_OPERATIONS, "PIN_REQUIRED_ACTIONS": PIN_REQUIRED_ACTIONS, "e2e_sign_data": e2e_sign_data})
source_classes("api.py", {"NioAccountClient", "NioApiClient", "NioSignError"}, ns)


class HttpSession(Session):
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


class AccountAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_sms_login_and_same_identity(self):
        session = HttpSession({"result_code": "success"})
        client = ns["NioAccountClient"](session, profile=PROFILE, query=QUERY, sign_secret="test", user_agent="official")
        self.assertEqual(await client.async_authenticate(), {})
        session.response = Response({"result_code": "success", "data": {"access_token": "new", "refresh_token": "refresh"}})
        self.assertEqual((await client.async_authenticate("012345"))["token"], "new")
        self.assertEqual(len(session.calls), 2)
        self.assertNotIn("Authorization", session.calls[0][1]["headers"])
        self.assertEqual(session.calls[0][1]["headers"]["X-Requested-Type"], "Account")
        self.assertEqual(session.calls[0][1]["headers"]["User-Agent"], "official")
        with self.assertRaises(ns["NioApiError"]):
            await client.async_authenticate()
        self.assertEqual(len(session.calls), 2)

    async def test_login_requires_explicit_sms(self):
        session = HttpSession({"result_code": "success"})
        client = ns["NioAccountClient"](session, profile=PROFILE, query=QUERY, sign_secret="test", user_agent="official")
        with self.assertRaises(ns["NioApiError"]):
            await client.async_authenticate("123456")
        self.assertEqual(session.calls, [])

    async def test_risk_response_stops_sms_flow(self):
        session = HttpSession({"result_code": "captcha_required"}, 403)
        client = ns["NioAccountClient"](session, profile=PROFILE, query=QUERY, sign_secret="test", user_agent="official")
        with self.assertRaises(ns["NioRateLimitError"]):
            await client.async_authenticate()
        with self.assertRaises(ns["NioApiError"]):
            await client.async_authenticate()
        self.assertEqual(len(session.calls), 1)

    async def test_journey_query_drops_rvs_fields_and_keeps_device(self):
        from urllib.parse import parse_qsl, urlsplit
        session = HttpSession({"result_code": "success", "data": {"journey": None}})
        client = ns["NioApiClient"](session, token="test", vehicle_id="own", query=QUERY, sign_secret="test", user_agent="official")
        self.assertEqual(await client.async_get_journey(), {"journey": None})
        url, headers = session.calls[0]
        params = dict(parse_qsl(urlsplit(url).query))
        self.assertNotIn("field", params)
        self.assertEqual(params["vehicle_id"], "own")
        self.assertEqual(params["device_id"], "same-device")
        self.assertEqual(headers["headers"]["User-Guid"], "same-device")

    async def test_control_sends_once_and_does_not_claim_execution(self):
        session = HttpSession({"result_code":"success", "data":{"command_id":"cmd"}})
        client = ns["NioApiClient"](session, token="test", vehicle_id="own", query=QUERY, sign_secret="test", user_agent="official")
        result = await client.async_send_control("findme")
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(len(session.calls), 1)
        url, kwargs = session.calls[0]
        self.assertTrue(url.startswith("https://icar.nio.com:4430/api/1/vehicle/own/command/findme?"))
        self.assertEqual(kwargs["headers"]["X-Requested-Type"], "RemoveDeviceId")
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/x-www-form-urlencoded")
        with self.assertRaises(ns["NioApiError"]):
            await client.async_send_control("findme")
        self.assertEqual(len(session.calls), 1)

    async def test_control_risk_blocks_followup_requests(self):
        session = HttpSession({"result_code":"risk_control"}, 403)
        client = ns["NioApiClient"](session, token="test", vehicle_id="own", query=QUERY, sign_secret="test", user_agent="official")
        result = await client.async_send_control("findme")
        self.assertEqual(result["status"], "blocked")
        with self.assertRaises(ns["NioRateLimitError"]):
            await client.async_send_control("findme")
        self.assertEqual(len(session.calls), 1)

    async def test_virtual_key_summary_never_returns_key_material(self):
        session = HttpSession({"result_code":"success", "data":{"owner":{"key":"private"}, "auth_users":[{"key":"private2"}]}})
        client = ns["NioApiClient"](session, token="test", vehicle_id="own", query=QUERY, sign_secret="test", user_agent="official")
        result = await client.async_get_virtual_key_summary()
        self.assertEqual(result["authorized_user_count"], 1)
        self.assertTrue(result["cloud_query_supported"])
        self.assertNotIn("private", str(result))
        self.assertNotIn("Host", session.calls[0][1]["headers"])

    async def test_journey_risk_cooldown_is_shared_with_status(self):
        session = HttpSession({"result_code": "risk_control"}, 429)
        client = ns["NioApiClient"](session, token="test", vehicle_id="own", query=QUERY, sign_secret="test", user_agent="official")
        with self.assertRaises(ns["NioRateLimitError"]):
            await client.async_get_journey()
        with self.assertRaises(ns["NioRateLimitError"]):
            await client.async_get_status()
        self.assertEqual(len(session.calls), 1)


class HistoryBase(Base):
    def async_add_listener(self, callback):
        return lambda: None


class HistoryStore(Store):
    def async_delay_save(self, factory, seconds):
        self.data = factory()


clock = SimpleNamespace(utcnow=lambda: datetime.fromtimestamp(BASE + 600, timezone.utc), DEFAULT_TIME_ZONE=timezone(timedelta(hours=8)))
hns = ns.copy()
hns.update({"DataUpdateCoordinator": HistoryBase, "Store": HistoryStore, "dt_util": clock,
             "MAX_POINTS": MAX_POINTS, "MAX_JOURNEYS": MAX_JOURNEYS, "telemetry_point": telemetry_point,
             "append_point": append_point, "normalize_journey": normalize_journey, "merge_journey": merge_journey,
             "history_summary": history_summary, "driving_segments": driving_segments, "daily_history": daily_history})
source_classes("history_coordinator.py", {"NioHistoryCoordinator"}, hns)


def coordinator(enabled=False):
    entry = SimpleNamespace(options={"journeys_enabled": enabled, "battery_capacity_kwh": 75},
                            entry_id="test", async_on_unload=lambda remove: None)
    status = SimpleNamespace(last_update_success=True, data={}, client=SimpleNamespace(), async_add_listener=lambda callback: (lambda: None))
    return hns["NioHistoryCoordinator"](SimpleNamespace(config=SimpleNamespace(time_zone="Asia/Shanghai")), entry, status)


class HistoryAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_restore_and_summary(self):
        instance = coordinator()
        instance._store.data = {"points": [point(0), point(1)], "journeys": [], "last_journey_fetch": None}
        await instance.async_setup()
        self.assertEqual(instance.data["measured_consumption"], 15)
        self.assertEqual(instance.data["history_point_count"], 2)
        self.assertEqual(instance.update_interval, timedelta(hours=1))
        result = await instance._async_update_data()
        self.assertEqual(result["history_point_count"], 2)

    async def test_hourly_journey_persists_and_deduplicates(self):
        instance = coordinator(True)
        async def fetch():
            return {"journey": {"trip_id": "test", "start_time": BASE, "end_time": BASE + 600, "trip_odometer": 5}}
        instance.status.client.async_get_journey = fetch
        await instance.async_setup()
        await instance._async_update_data()
        await instance._async_update_data()
        self.assertEqual(len(instance._store.data["journeys"]), 1)
        self.assertEqual(instance.history_response()["coverage"], "observed_only")
        self.assertEqual(instance.history_response()["journeys"][0]["distance_km"], 5)

    async def test_error_backoff_without_erasing_history(self):
        instance = coordinator(True)
        instance._points = [point(0), point(1)]
        async def fetch():
            raise ns["NioApiError"]("api_not_accessible")
        instance.status.client.async_get_journey = fetch
        with self.assertRaises(RuntimeError):
            await instance._async_update_data()
        self.assertEqual(instance.update_interval, timedelta(days=1))
        self.assertEqual(len(instance.history_response()["points"]), 2)

    async def test_status_failure_does_not_query_journey(self):
        instance = coordinator(True)
        instance.status.last_update_success = False
        result = await instance._async_update_data()
        self.assertEqual(result["history_point_count"], 0)


if __name__ == "__main__":
    unittest.main()
