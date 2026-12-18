import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from test_history_adapter import ns, source_classes, HttpSession, HistoryBase, HistoryStore
from nio_core.checkin import checkin_data
from nio_core.signing import compute_signature

ns["checkin_data"] = checkin_data
ns["compute_signature"] = compute_signature
# Exercise the enabled flow while the deployment keeps the production kill switch off.
ns["CHECKIN_ENABLED"] = True
source_classes("api.py", {"NioApiClient"}, ns)
clock = SimpleNamespace(now=lambda: datetime(2026,12,18,10,tzinfo=timezone.utc))
cns = ns.copy()
cns.update({"DataUpdateCoordinator":HistoryBase, "Store":HistoryStore, "dt_util":clock})
source_classes("checkin_coordinator.py", {"NioCheckinCoordinator"}, cns)


class CheckinTests(unittest.IsolatedAsyncioTestCase):
    def test_official_fields_missing_and_zero(self):
        result = checkin_data({"result_code":"success", "data":{"checked_in":True,"credit":0,"stats":{"continuous_checkin_days":1}}})
        self.assertTrue(result["checked_in"])
        self.assertEqual(result["continuous_days"],1)
        self.assertEqual(result["checkin_credit"],0)
        result = checkin_data({"result_code":"success", "data":{}})
        self.assertIsNone(result["checked_in"])
        self.assertIsNone(result["continuous_days"])
        with self.assertRaises(ValueError):
            checkin_data({"result_code":"error"})

    async def test_exact_official_endpoint_and_form(self):
        from urllib.parse import parse_qsl,urlsplit
        session = HttpSession({"result_code":"success","data":{"checked_in":True,"stats":{"continuous_days":2}}})
        client = ns["NioApiClient"](session,token="test",vehicle_id="own",query="app_id=10001&device_id=same&field=soc&timestamp=1",sign_secret="test",user_agent="official")
        result = await client.async_checkin()
        self.assertTrue(result["checked_in"])
        url, kwargs = session.calls[0]
        self.assertEqual(urlsplit(url).path,"/c/award_cn/checkin")
        form = dict(parse_qsl(kwargs["data"]))
        self.assertEqual(form["event"],"checkin")
        self.assertIn("report_time",form)
        self.assertNotIn("Host",kwargs["headers"])

    def make_coordinator(self, enabled=True):
        entry=SimpleNamespace(options={"checkin_enabled":enabled},entry_id="test",async_on_unload=lambda remove:None)
        return cns["NioCheckinCoordinator"](None,entry,SimpleNamespace())

    async def test_success_is_sent_once_and_restores(self):
        coordinator=self.make_coordinator()
        count=[]
        async def checkin():
            count.append(1)
            return {"checked_in":True,"continuous_days":1}
        coordinator.client.async_checkin=checkin
        await coordinator.async_setup()
        self.assertTrue((await coordinator.async_checkin_once())["checked_in_today"])
        await coordinator.async_checkin_once()
        self.assertEqual(len(count),1)
        restored=self.make_coordinator()
        restored._store.data=coordinator._store.data
        await restored.async_setup()
        self.assertTrue((await restored.async_checkin_once())["checked_in_today"])
        self.assertEqual(len(count),1)

    async def test_failed_attempt_is_saved_and_not_repeated(self):
        coordinator=self.make_coordinator()
        count=[]
        async def checkin():
            count.append(1)
            raise ns["NioApiError"]("failure")
        coordinator.client.async_checkin=checkin
        with self.assertRaises(ns["NioApiError"]):
            await coordinator.async_checkin_once()
        self.assertEqual(coordinator._store.data["attempt_day"],"2026-12-18")
        self.assertEqual((await coordinator.async_checkin_once())["checkin_status"],"failed")
        self.assertEqual(len(count),1)

    async def test_disabled_never_sends(self):
        coordinator=self.make_coordinator(False)
        with self.assertRaises(ns["NioApiError"]):
            await coordinator.async_checkin_once()

    async def test_concurrent_requests_are_single_send(self):
        coordinator=self.make_coordinator()
        count=[]
        async def checkin():
            count.append(1)
            await asyncio.sleep(0)
            return {"checked_in":True}
        coordinator.client.async_checkin=checkin
        await asyncio.gather(coordinator.async_checkin_once(),coordinator.async_checkin_once())
        self.assertEqual(len(count),1)


if __name__ == "__main__":
    unittest.main()
