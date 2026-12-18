import ast
import asyncio
import importlib.util
import logging
import json
import sys
import time
import unittest
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1] / "custom_components/nio"
sys.path.insert(0, str(ROOT))
import orders
from nio_core.identity import ClientIdentity


class Base:
    @classmethod
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, hass, logger, **kwargs):
        self.hass = hass
        self.config_entry = kwargs["config_entry"]
        self.update_interval = kwargs["update_interval"]

    def async_set_updated_data(self, data):
        self.data = data

    async def async_refresh(self):
        self.data = await self._async_update_data()


class Store:
    def __init__(self, *args):
        self.data = None

    async def async_load(self):
        return deepcopy(self.data)

    async def async_save(self, data):
        self.data = deepcopy(data)


def source_classes(filename, names, namespace):
    tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
    module = ast.parse("from __future__ import annotations")
    module.body.extend(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name in names)
    exec(compile(ast.fix_missing_locations(module), filename, "exec"), namespace)
    return namespace


const_spec = importlib.util.spec_from_file_location("nio_test_const", ROOT / "const.py")
const = importlib.util.module_from_spec(const_spec)
const_spec.loader.exec_module(const)
namespace = {key: value for key, value in vars(const).items() if key.isupper()}
namespace.update({"time": time, "json": json, "Any": object, "URL": lambda value, **kwargs: value,
                  "aiohttp": SimpleNamespace(ClientError=ConnectionError, ContentTypeError=ValueError),
                  "ClientIdentity": ClientIdentity, "parse_qsl": parse_qsl, "urlencode": urlencode,
                  "app_ver_from_query": lambda query: dict(parse_qsl(query)).get("app_ver"),
                  "build_orders_query": orders.build_orders_query,
                  "classify_orders_result": orders.classify_orders_result, "extract_orders": orders.extract_orders})
source_classes("api.py", {"NioApiError", "NioRateLimitError", "NioAuthError", "NioOrdersClient"}, namespace)
namespace.update({"DataUpdateCoordinator": Base, "Store": Store, "timedelta": timedelta,
                  "orders_logic": orders, "_now_ms": lambda: 1800000000000, "_LOGGER": logging.getLogger(__name__),
                  "SYNC_IDLE": "idle", "SYNC_BACKFILLING": "backfilling", "SYNC_UP_TO_DATE": "up_to_date",
                  "UpdateFailed": RuntimeError, "ConfigEntryAuthFailed": PermissionError, "asyncio": asyncio,
                  "BACKFILL_PAGE_GAP": 0})
source_classes("orders_coordinator.py", {"NioOrdersCoordinator"}, namespace)
Client = namespace["NioOrdersClient"]
Coordinator = namespace["NioOrdersCoordinator"]
RateLimit = namespace["NioRateLimitError"]


class Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def json(self, **kwargs):
        return self.payload


class Session:
    def __init__(self, payload, status=200):
        self.response = Response(payload, status)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def coordinator(options=None):
    entry = SimpleNamespace(options=options or {}, data={"vehicle_id": "own"}, entry_id="test")
    client = SimpleNamespace(last_response=None)
    instance = Coordinator(None, entry, client)
    instance.imports = []
    instance._import_statistics = lambda **kwargs: instance.imports.append(kwargs)
    return instance


class OrdersAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_official_identity_and_version(self):
        session = Session({"resultCode": "0000", "resultData": {"data": [], "hasMore": False}})
        client = Client(session, token="synthetic-token", query="device_id=same-device&app_ver=6.4.0", user_agent="official-main")
        self.assertEqual(await client.async_fetch_page(), ([], False))
        url, kwargs = session.calls[0]
        query = dict(parse_qsl(urlsplit(url).query))
        self.assertEqual(query["app_ver"], "6.4.0")
        self.assertEqual(query["nioAppVersion"], "6.4.0")
        self.assertEqual(query["region"], "cn")
        self.assertEqual(kwargs["headers"]["User-Agent"], "official-main")
        self.assertEqual(kwargs["headers"]["User-Guid"], "same-device")
        self.assertEqual(kwargs["data"], "{}")

    async def test_rate_limit_prevents_followup(self):
        for status, code in ((429, "error"), (403, "captcha_required")):
            session = Session({"resultCode": code}, status)
            client = Client(session, token="test")
            with self.assertRaises(RateLimit):
                await client.async_fetch_page()
            with self.assertRaises(RateLimit):
                await client.async_fetch_page()
            self.assertEqual(len(session.calls), 1)

    async def test_malformed_payload(self):
        for payload in ([], "bad", None):
            with self.assertRaises(namespace["NioApiError"]):
                await Client(Session(payload), token="test").async_fetch_page()

    async def test_disabled_is_unknown_not_zero(self):
        instance = coordinator()
        await instance.async_setup()
        self.assertIsNone(instance.update_interval)
        self.assertIsNone(instance.data["order_total"])
        self.assertNotIn("swap_total_cost", instance.data)

    async def test_partial_seed_restores_without_requests(self):
        instance = coordinator({"orders_enabled": True})
        instance._store.data = {"ledger": {"own1": {"orderNo": "own1", "vehicleId": "own", "createTime": 1799999990000}},
                                "backfill_complete": False, "backfill_offset": 0, "last_sync_time": 1799999999000}
        await instance.async_setup()
        self.assertEqual(instance.data["orders_coverage"], "recent")
        self.assertEqual(instance.data["order_total"], 1)
        self.assertIsNone(instance._backfill_task)
        self.assertEqual(instance.orders_response()["coverage"], "recent")
        self.assertEqual(instance.update_interval, timedelta(hours=12))

    async def test_recent_sync_filters_and_persists(self):
        instance = coordinator({"orders_enabled": True})
        async def fetch():
            return [{"orderNo": "own1", "vehicleId": "own", "createTime": 1799999990000},
                    {"orderNo": "other1", "vehicleId": "other", "createTime": 1799999990000}]
        instance.client.async_fetch_recent = fetch
        result = await instance._async_update_data()
        self.assertEqual(result["order_total"], 1)
        self.assertEqual(result["orders_coverage"], "recent")
        self.assertEqual(instance.imports, [])
        self.assertEqual(instance._store.data["last_sync_time"], 1800000000000)
        await instance._async_update_data()
        self.assertEqual(len(instance._ledger), 1)

    async def test_backfill_cursor_counts_unfiltered_page(self):
        instance = coordinator({"orders_enabled": True, "orders_backfill": True})
        calls = []
        async def fetch(*, offset, limit, cursor):
            calls.append(offset)
            instance.client.last_cursor = {"lastCursorCreateTime": 1799999990000, "lastCursorId": 1}
            return ([{"orderNo": "own1", "vehicleId": "own", "createTime": 1799999990000},
                     {"orderNo": "other1", "vehicleId": "other", "createTime": 1799999990000}], True) if offset == 0 else ([], False)
        instance.client.async_fetch_page = fetch
        await instance._run_backfill()
        self.assertEqual(calls, [0, 2])
        self.assertEqual(len(instance._ledger), 1)
        self.assertTrue(instance._backfill_complete)
        self.assertEqual(instance._snapshot()["orders_coverage"], "complete")
        self.assertEqual(len(instance.imports), 1)

    async def test_cursor_is_sent_in_query_and_body(self):
        response = {"resultCode": "0000", "resultData": {"data": [], "hasMore": False,
                    "lastCursorCreateTime": 1799999990000, "lastCursorId": 10}}
        session = Session(response)
        client = Client(session, token="test")
        cursor = {"lastCursorCreateTime": 1800000000000, "lastCursorId": 11}
        await client.async_fetch_page(cursor=cursor)
        url, kwargs = session.calls[0]
        params = dict(parse_qsl(urlsplit(url).query))
        self.assertEqual(params["lastCursorId"], "11")
        self.assertEqual(json.loads(kwargs["data"]), cursor)
        self.assertEqual(client.last_cursor["lastCursorId"], 10)

    async def test_repeated_cursor_stops_without_completing(self):
        instance = coordinator({"orders_enabled": True, "orders_backfill": True})
        cursor = {"lastCursorCreateTime": 1799999990000, "lastCursorId": 1}
        instance._backfill_cursor = cursor
        async def fetch(**kwargs):
            instance.client.last_cursor = cursor
            return [{"orderNo": "same", "vehicleId": "own"}], True
        instance.client.async_fetch_page = fetch
        await instance._run_backfill()
        self.assertTrue(instance._backfill_stalled)
        self.assertFalse(instance._backfill_complete)
        self.assertTrue(instance._store.data["backfill_stalled"])
        self.assertEqual(instance.imports, [])

    async def test_repeated_page_stops_with_changed_cursor(self):
        instance = coordinator({"orders_enabled": True, "orders_backfill": True})
        instance._last_page_ids = ["same"]
        async def fetch(**kwargs):
            instance.client.last_cursor = {"lastCursorCreateTime": 1799999990000, "lastCursorId": 2}
            return [{"orderNo": "same", "vehicleId": "own"}], True
        instance.client.async_fetch_page = fetch
        await instance._run_backfill()
        self.assertTrue(instance._backfill_stalled)
        self.assertFalse(instance._backfill_complete)

    async def test_page_timestamp_survives_reload(self):
        instance = coordinator({"orders_enabled": True})
        instance._store.data = {"ledger": {}, "backfill_complete": False, "backfill_offset": 50,
                                "last_sync_time": 1799999999000, "last_page_fetch": 1799999998000}
        await instance.async_setup()
        self.assertEqual(instance._last_page_fetch, 1799999998000)
        await instance._persist()
        self.assertEqual(instance._store.data["last_page_fetch"], 1799999998000)

    async def test_older_cursor_resumes_conservatively(self):
        instance = coordinator({"orders_enabled": True})
        instance._store.data = {"ledger": {}, "backfill_complete": False, "backfill_offset": 50,
                                "last_sync_time": 1799999999000}
        await instance.async_setup()
        self.assertEqual(instance._last_page_fetch, 1800000000000)

    async def test_coordinator_rate_limit_interval(self):
        instance = coordinator({"orders_enabled": True})
        async def fetch():
            raise RateLimit(86400)
        instance.client.async_fetch_recent = fetch
        with self.assertRaises(RuntimeError):
            await instance._async_update_data()
        self.assertEqual(instance.update_interval, timedelta(days=1))


if __name__ == "__main__":
    unittest.main()
