import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))

from nio_core.signing import compute_signature
from nio_core.ws import (
    WS_CONNECT_PATH,
    WS_STATUS_FIELDS,
    app_id_from_query,
    build_status_request,
    build_ws_connect_url,
    build_ws_headers,
    encode_json,
    extract_command_result,
    extract_status_event,
    merge_status_payloads,
    merge_ws_status,
    parse_ws_event,
    preserve_live_on_poll,
)

VID = "vehicle123"
CAPTURED_QUERY = (
    "lang=zh-cn&device_id=DEV123&app_channel=nio&app_id=10001&region=cn&"
    "language=zh-cn&app_ver=6.4.0&field=door&field=soc&timestamp=1&sign=old"
)


class UrlAndRequestTests(unittest.TestCase):
    def test_connect_url_is_signed_and_filters_status_parameters(self):
        url = build_ws_connect_url(
            vehicle_id=VID,
            query=CAPTURED_QUERY,
            sign_secret="SECRET",
            token="TOKEN",
            timestamp=1800000000,
        )
        parsed = urlparse(url)
        self.assertEqual(parsed.scheme, "wss")
        self.assertEqual(parsed.hostname, "icar.nio.com")
        self.assertEqual(parsed.port, 4430)
        self.assertEqual(parsed.path, WS_CONNECT_PATH)

        items = parse_qsl(parsed.query, keep_blank_values=True)
        names = [key for key, _ in items]
        self.assertEqual(items[0], ("vehicle_id", VID))
        self.assertNotIn("field", names)
        self.assertNotIn("timestamp_old", names)
        self.assertEqual([value for key, value in items if key == "timestamp"], ["1800000000"])
        unsigned = [(key, value) for key, value in items if key != "sign"]
        expected = compute_signature(
            "GET", WS_CONNECT_PATH, unsigned, "SECRET", "Bearer TOKEN"
        )
        self.assertEqual(dict(items)["sign"], expected)

    def test_headers_and_app_id(self):
        headers = build_ws_headers(token="TOKEN", query=CAPTURED_QUERY, user_agent="UA")
        self.assertEqual(headers["Authorization"], "Bearer TOKEN")
        self.assertEqual(headers["User-Agent"], "UA")
        self.assertEqual(headers["User-Guid"], "DEV123")
        self.assertEqual(app_id_from_query(CAPTURED_QUERY), "10001")

    def test_status_request_shape(self):
        request = build_status_request(
            vehicle_id=VID,
            session_key="SESSION",
            app_id="10001",
            request_id="REQ",
            timestamp_ms=1800000000123,
        )
        self.assertEqual(request["request_id"], "REQ")
        self.assertEqual(request["timestamp"], 1800000000123)
        self.assertEqual(request["app_id"], "10001")
        self.assertEqual(request["action"], "vehicle_status")
        self.assertEqual(request["command_type"], "vehicle_status")
        self.assertEqual(request["scenario"], "http_request")
        self.assertEqual(request["vehicle_id"], VID)
        self.assertEqual(request["session_key"], "SESSION")
        self.assertEqual(request["params"]["action"], "vehicle_status")
        self.assertEqual(request["params"]["field"], list(WS_STATUS_FIELDS))
        encoded = encode_json(request)
        self.assertNotIn(" ", encoded)
        self.assertEqual(parse_ws_event(encoded), request)

    def test_requires_core_credentials(self):
        with self.assertRaises(ValueError):
            build_ws_connect_url(vehicle_id=VID, query=CAPTURED_QUERY, sign_secret="", token="T")
        with self.assertRaises(ValueError):
            build_status_request(vehicle_id=VID, session_key="")


class StatusMergeTests(unittest.TestCase):
    def test_partial_ws_status_deep_merges_without_mutating(self):
        current = {
            "door_status": {
                "vehicle_lock_status": 1,
                "door_ajar_front_left_status": 1,
                "sample_time": 100,
            },
            "soc_status": {"soc": 76.5},
            "_nio_fetched_at": 10,
            "_nio_controls_enabled": True,
        }
        incoming = {
            "vehicle_id": VID,
            "door_status": {"vehicle_lock_status": 0, "sample_time": 200},
        }
        merged = merge_ws_status(current, incoming, push_at_ms=300)
        self.assertEqual(merged["door_status"]["vehicle_lock_status"], 0)
        self.assertEqual(merged["door_status"]["door_ajar_front_left_status"], 1)
        self.assertEqual(merged["door_status"]["sample_time"], 200)
        self.assertEqual(merged["soc_status"], {"soc": 76.5})
        self.assertEqual(merged["_nio_fetched_at"], 10)
        self.assertTrue(merged["_nio_controls_enabled"])
        self.assertEqual(merged["_nio_push_at"], 300)
        self.assertEqual(merged["_nio_ws_last_event_type"], "vehl_status")
        self.assertEqual(current["door_status"]["vehicle_lock_status"], 1)

    def test_extract_status_rejects_other_vehicle(self):
        event = {
            "event_type": "vehl_status",
            "event_data": {"vehicle_id": VID, "soc_status": {"soc": 80}},
        }
        self.assertEqual(
            extract_status_event(event, expected_vehicle_id=VID),
            {"soc_status": {"soc": 80}},
        )
        self.assertIsNone(extract_status_event(event, expected_vehicle_id="other"))
        self.assertIsNone(
            extract_status_event({"event_type": "cmd_result", "event_data": {}})
        )

    def test_preserve_live_section_during_inflight_poll(self):
        fetched = {
            "door_status": {"vehicle_lock_status": 1, "sample_time": 100},
            "soc_status": {"soc": 76.0},
        }
        live = {
            "door_status": {"vehicle_lock_status": 0, "sample_time": 300},
            "soc_status": {"soc": 76.5},
            "_nio_push_at": 300,
            "_nio_ws_last_event_at": 300,
            "_nio_ws_last_event_type": "vehl_status",
        }
        combined = preserve_live_on_poll(
            fetched,
            live,
            live_section_times={"door_status": 250, "soc_status": 150},
            request_started_ms=200,
        )
        # door_status changed after the poll started -> keep WS value.
        self.assertEqual(combined["door_status"]["vehicle_lock_status"], 0)
        # soc_status predates the poll -> use the newer REST value.
        self.assertEqual(combined["soc_status"], {"soc": 76.0})
        self.assertEqual(combined["_nio_push_at"], 300)

        older_poll = preserve_live_on_poll(
            fetched,
            live,
            live_section_times={"door_status": 250},
            request_started_ms=400,
        )
        self.assertEqual(older_poll["door_status"], fetched["door_status"])


class CommandResultTests(unittest.TestCase):
    def test_failure_carries_status_but_is_not_marked_ok(self):
        event = {
            "event_type": "cmd_result",
            "event_data": {
                "command_type": "rvs_set_doorlock",
                "status": "success",
                "result_code": "",
                "fail_reason": "暂时无法远程控制车门",
                "additional_info": {
                    "door_status": {"vehicle_lock_status": 1, "sample_time": 9},
                    "unrelated": "drop-me",
                },
            },
        }
        result = extract_command_result(event)
        self.assertFalse(result["ok"])
        self.assertEqual(result["fail_reason"], "暂时无法远程控制车门")
        self.assertEqual(
            result["status_payload"],
            {"door_status": {"vehicle_lock_status": 1, "sample_time": 9}},
        )

    def test_success_without_fail_reason(self):
        event = {
            "event_type": "cmd_result",
            "event_data": {
                "command_type": "rvs_set_doorlock",
                "status": "success",
                "fail_reason": "",
                "additional_info": {},
            },
        }
        result = extract_command_result(event)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status_payload"], {})


if __name__ == "__main__":
    unittest.main()
