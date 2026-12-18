import hashlib
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from nio_core.push import (
    build_bind_request,
    build_register_request,
    decode_nextev_message,
    extract_navi,
    merge_push_status,
    push_sign,
    vehicle_status_from_message,
)


def _varint(value):
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _tag(field, wire):
    return _varint((field << 3) | wire)


def _string_field(field, text):
    raw = text.encode("utf-8")
    return _tag(field, 2) + _varint(len(raw)) + raw


def _bytes_field(field, raw):
    return _tag(field, 2) + _varint(len(raw)) + raw


def _varint_field(field, value):
    return _tag(field, 0) + _varint(value)


def encode_message(*, version=1, msg_id="m1", publish_ts=1797587000, ttl=60,
                   msg_type=3, sub_type=0, params=None):
    out = _varint_field(1, version) + _string_field(2, msg_id)
    out += _varint_field(3, publish_ts) + _varint_field(4, ttl)
    out += _varint_field(5, msg_type) + _varint_field(6, sub_type)
    for key, value in (params or {}).items():
        param = _string_field(1, key) + _string_field(2, value)
        out += _bytes_field(7, param)
    return out


NAVI_INFO = {
    "navi_state": 1,
    "navi_data": [{
        "name": "Home", "address": "1 Test Road", "latitude": 31.2, "longitude": 121.5,
        "distance": 5200, "remain_time": 600, "arrive_time": "18:30", "arrive_ts": 1797588000,
        "map_id": "m", "type": "poi", "uid": "u",
    }],
}


class DecodeTests(unittest.TestCase):
    def test_roundtrip_with_vehicle_status(self):
        status = {"navi_info": NAVI_INFO, "door_status": {"vehicle_lock_status": 1}}
        payload = encode_message(params={"vehicle_status": json.dumps(status)})
        decoded = decode_nextev_message(payload)
        self.assertEqual(decoded["id"], "m1")
        self.assertEqual(decoded["type"], "data_report")
        self.assertEqual(decoded["publish_ts"], 1797588000 - 1000)
        self.assertEqual(vehicle_status_from_message(decoded), status)

    def test_unknown_type_kept_numeric(self):
        decoded = decode_nextev_message(encode_message(msg_type=9))
        self.assertEqual(decoded["type"], 9)

    def test_non_status_message_ignored(self):
        decoded = decode_nextev_message(encode_message(params={"other": "x"}))
        self.assertIsNone(vehicle_status_from_message(decoded))

    def test_invalid_json_ignored(self):
        decoded = decode_nextev_message(encode_message(params={"vehicle_status": "{bad"}))
        self.assertIsNone(vehicle_status_from_message(decoded))

    def test_empty_payload(self):
        self.assertEqual(decode_nextev_message(b""), {"params": {}})


class SignTests(unittest.TestCase):
    def test_register_sign_formula(self):
        params = {"b": "2", "a": "1", "hash_type": "sha256"}
        expected = hashlib.sha256(b"POST/api/1/message/register_client?a=1&b=2&hash_type=sha256SECRET").hexdigest()
        self.assertEqual(push_sign("/api/1/message/register_client", params, "SECRET"), expected)

    def test_bind_sign_appends_secret_then_token(self):
        params = {"a": "1"}
        expected = hashlib.sha256(b"POST/p?a=1SECRETTOKEN").hexdigest()
        self.assertEqual(push_sign("/p", params, "SECRET", "TOKEN"), expected)

    def test_register_request_shape(self):
        url, query, body = build_register_request(
            device_id="DEV", app_ver="6.4.0", model="V2309A", nonce="N" * 32,
            timestamp=1797587000, secret="S",
        )
        self.assertTrue(url.startswith("https://app.nio.com/api/1/message/register_client?"))
        self.assertEqual(query["app_id"], "10001")
        self.assertEqual(query["lang"], "zh")
        self.assertEqual(query["hash_type"], "sha256")
        self.assertIn("sign", query)
        self.assertNotIn("sign", body)
        self.assertEqual(body["device_id"], "DEV")
        self.assertEqual(body["app_version"], "6.4.0")
        self.assertEqual(body["os"], "android")

    def test_bind_request_shape(self):
        url, query, body, headers = build_bind_request(
            device_id="DEV", app_ver="6.4.0", model="V2309A", nonce="N" * 32,
            timestamp=1797587000, secret="S", token="T", account_id="42", client_id="CID",
        )
        self.assertTrue(url.startswith("https://app.nio.com/api/1/message/bind_client?"))
        self.assertEqual(body["account_id"], "42")
        self.assertEqual(body["client_id"], "CID")
        self.assertNotIn("app_version", body)
        self.assertEqual(headers["Authorization"], "T")  # raw token, no Bearer prefix
        self.assertIn("sign", query)


class NaviTests(unittest.TestCase):
    def test_extract(self):
        navi = extract_navi({"navi_info": NAVI_INFO})
        self.assertEqual(navi["name"], "Home")
        self.assertEqual(navi["address"], "1 Test Road")
        self.assertEqual(navi["latitude"], 31.2)
        self.assertEqual(navi["distance"], 5200)
        self.assertEqual(navi["navi_state"], 1)

    def test_absent_or_empty(self):
        self.assertIsNone(extract_navi({}))
        self.assertIsNone(extract_navi({"navi_info": None}))
        self.assertIsNone(extract_navi({"navi_info": {"navi_state": 0, "navi_data": []}}))
        self.assertIsNone(extract_navi({"navi_info": {"navi_data": [None]}}))


class MergeTests(unittest.TestCase):
    def test_partial_overlay_keeps_other_sections(self):
        current = {"soc_status": {"soc": 80}, "door_status": {"vehicle_lock_status": 1},
                   "_nio_fetched_at": 1, "_nio_controls_enabled": False}
        pushed = {"navi_info": NAVI_INFO, "door_status": {"vehicle_lock_status": 0}}
        merged = merge_push_status(current, pushed, push_at_ms=2)
        self.assertEqual(merged["soc_status"], {"soc": 80})
        self.assertEqual(merged["door_status"], {"vehicle_lock_status": 0})
        self.assertEqual(merged["navi_info"], NAVI_INFO)
        self.assertEqual(merged["_nio_fetched_at"], 1)
        self.assertFalse(merged["_nio_controls_enabled"])
        self.assertEqual(merged["_nio_push_at"], 2)

    def test_current_not_mutated(self):
        current = {"a": 1}
        merge_push_status(current, {"b": 2}, push_at_ms=3)
        self.assertEqual(current, {"a": 1})


if __name__ == "__main__":
    unittest.main()