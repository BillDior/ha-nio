import hashlib
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "nio"
sys.path.insert(0, str(COMPONENT))

from nio_core.identity import ClientIdentity
from nio_core.models import VehicleSnapshot, number, sample_datetime
from nio_core.signing import compute_signature, resign_query


class SigningTests(unittest.TestCase):
    def test_signature_uses_sorted_decoded_items_and_full_authorization(self):
        items = [("field", "tyre"), ("name", "测试"), ("field", "soc")]
        target = "GET/api/2/rvs/vehicle/test/status?field=soc&field=tyre&name=测试test-secretBearer test-token"
        expected = hashlib.md5(target.encode("utf-8")).hexdigest()
        self.assertEqual(
            compute_signature("GET", "/api/2/rvs/vehicle/test/status", items, "test-secret", "Bearer test-token"),
            expected,
        )

    def test_original_sign_is_excluded(self):
        items = [("a", "1")]
        expected = compute_signature("GET", "/test", items, "secret", "")
        self.assertEqual(
            compute_signature("GET", "/test", [*items, ("sign", "old")], "secret", ""),
            expected,
        )

    def test_authorization_is_not_normalized(self):
        first = compute_signature("GET", "/test", [("a", "1")], "secret", "Bearer token")
        second = compute_signature("GET", "/test", [("a", "1")], "secret", "token")
        self.assertNotEqual(first, second)

    def test_resign_preserves_repeated_fields_and_unicode(self):
        query = "field=soc&name=%E6%B5%8B%E8%AF%95&field=tyre&timestamp=1234567890&sign=old"
        result = resign_query("GET", "/test", query, "secret", "Bearer token", timestamp=1_797_537_000)
        items = parse_qsl(result, keep_blank_values=True)
        self.assertEqual([value for key, value in items if key == "field"], ["soc", "tyre"])
        self.assertEqual(dict(items)["name"], "测试")
        self.assertEqual(dict(items)["timestamp"], "1797537000")
        self.assertEqual(
            dict(items)["sign"],
            compute_signature("GET", "/test", items, "secret", "Bearer token"),
        )

    def test_old_timestamp_does_not_limit_new_signatures(self):
        query = "field=tyre&timestamp=1234567890&sign=old"
        first = resign_query("GET", "/test", query, "secret", "Bearer token", timestamp=1_797_537_000)
        second = resign_query("GET", "/test", query, "secret", "Bearer token", timestamp=1_797_709_800)
        self.assertNotEqual(dict(parse_qsl(first))["sign"], dict(parse_qsl(second))["sign"])
        self.assertEqual(dict(parse_qsl(second))["timestamp"], "1797709800")

    def test_millisecond_capture_keeps_millisecond_timestamp(self):
        result = resign_query(
            "GET", "/test", "timestamp=1234567890123&sign=old", "secret", "",
            timestamp=1_797_537_000.125,
        )
        self.assertEqual(dict(parse_qsl(result))["timestamp"], "1797537000125")

    def test_timestamp_is_required_and_unambiguous(self):
        for query in ["field=tyre&sign=old", "timestamp=1&timestamp=2&sign=old"]:
            with self.subTest(query=query), self.assertRaises(ValueError):
                resign_query("GET", "/test", query, "secret", "", timestamp=1_797_537_000)

    def test_blank_parameter_is_not_silently_dropped(self):
        result = resign_query("GET", "/test", "label=&timestamp=1234567890", "secret", "", timestamp=1_797_537_000)
        self.assertIn(("label", ""), parse_qsl(result, keep_blank_values=True))


class IdentityTests(unittest.TestCase):
    def test_identity_stays_with_its_query_and_captured_user_agent(self):
        identity = ClientIdentity.from_query(
            "app_id=10001&app_ver=6.4.0&device_id=test-device",
            user_agent="captured-main-app-UA", user_guid=" captured-guid ",
        )
        self.assertEqual(identity.app_id, "10001")
        self.assertEqual(identity.app_ver, "6.4.0")
        self.assertEqual(identity.request_headers("Bearer test-token"), {
            "Authorization": "Bearer test-token",
            "User-Agent": "captured-main-app-UA",
            "User-Guid": "captured-guid",
        })

    def test_user_guid_defaults_to_the_same_device(self):
        identity = ClientIdentity.from_query("device_id=test-device", user_agent="main-UA")
        self.assertEqual(identity.request_headers("Bearer token")["User-Guid"], "test-device")

    def test_absent_device_is_not_invented(self):
        identity = ClientIdentity.from_query("app_id=10001", user_agent="")
        self.assertEqual(identity.request_headers("Bearer token"), {"Authorization": "Bearer token"})

    def test_identity_does_not_hold_account_token(self):
        identity = ClientIdentity.from_query("device_id=test-device", user_agent="main-UA", user_guid="private-guid")
        identity.request_headers("Bearer private-token")
        self.assertNotIn("private-token", repr(identity))
        self.assertNotIn("private-guid", repr(identity))
        self.assertNotIn("test-device", repr(identity))


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.received = datetime(2026, 12, 18, 4, 0, tzinfo=timezone.utc)
        self.sampled = self.received - timedelta(hours=12)
        self.data = {"vehicle_id": "test-vehicle", "tyre_status": {
            "sample_time": int(self.sampled.timestamp() * 1000),
            "front_left_wheel_press_bar": "2.3", "front_left_wheel_temp": "15",
            "front_right_wheel_press_bar": 2.4, "front_right_wheel_temp": 16,
            "rear_left_wheel_press_bar": 2.5, "rear_left_wheel_temp": 17,
            "rear_right_wheel_press_bar": 2.6, "rear_right_wheel_temp": 18,
        }}

    def test_four_corners_have_explicit_pressure_and_temperature_units(self):
        snapshot = VehicleSnapshot.from_data(self.data, received_at=self.received)
        tyres = snapshot.tyres()
        self.assertEqual([tyre.corner for tyre in tyres], ["front_left", "front_right", "rear_left", "rear_right"])
        self.assertEqual([tyre.pressure_bar for tyre in tyres], [2.3, 2.4, 2.5, 2.6])
        self.assertEqual([tyre.temperature_c for tyre in tyres], [15, 16, 17, 18])

    def test_recent_receive_time_does_not_make_old_vehicle_sample_fresh(self):
        snapshot = VehicleSnapshot.from_data(self.data, received_at=self.received)
        self.assertEqual(snapshot.received_at, self.received)
        self.assertEqual(snapshot.section_sample_time("tyre_status"), self.sampled)
        self.assertEqual(snapshot.tyres()[0].age_seconds(self.received), 43_200)

    def test_missing_tyres_remain_unknown(self):
        snapshot = VehicleSnapshot.from_data({}, received_at=self.received)
        for tyre in snapshot.tyres():
            self.assertIsNone(tyre.pressure_bar)
            self.assertIsNone(tyre.temperature_c)
            self.assertIsNone(tyre.sampled_at)
            self.assertIsNone(tyre.age_seconds(self.received))

    def test_zero_measurements_are_not_treated_as_missing(self):
        snapshot = VehicleSnapshot.from_data({"tyre_status": {
            "front_left_wheel_press_bar": 0, "front_left_wheel_temp": 0,
        }}, received_at=self.received)
        self.assertEqual(snapshot.tyres()[0].pressure_bar, 0)
        self.assertEqual(snapshot.tyres()[0].temperature_c, 0)

    def test_source_mutation_does_not_change_snapshot(self):
        snapshot = VehicleSnapshot.from_data(self.data, received_at=self.received)
        self.data["tyre_status"]["front_left_wheel_press_bar"] = 9
        self.assertEqual(snapshot.tyres()[0].pressure_bar, 2.3)

    def test_invalid_sections_are_not_parsed_as_data(self):
        snapshot = VehicleSnapshot.from_data({"tyre_status": []}, received_at=self.received)
        self.assertEqual(snapshot.section("tyre_status"), {})

    def test_invalid_input_and_naive_clock_are_rejected(self):
        with self.assertRaises(ValueError):
            VehicleSnapshot.from_data([], received_at=self.received)
        with self.assertRaises(ValueError):
            VehicleSnapshot.from_data({}, received_at=datetime(2026, 12, 18))

    def test_sample_times_accept_seconds_and_milliseconds(self):
        seconds = self.sampled.timestamp()
        self.assertEqual(sample_datetime(seconds), sample_datetime(seconds * 1000))
        self.assertEqual(sample_datetime(str(int(seconds * 1000))), self.sampled)

    def test_invalid_sample_times_are_unknown(self):
        for value in [None, 0, -1, "invalid", True, float("inf"), 1e300]:
            with self.subTest(value=value):
                self.assertIsNone(sample_datetime(value))

    def test_non_numeric_measurements_are_unknown(self):
        for value in [None, True, False, "", "unknown", "NaN", "Infinity", {}, []]:
            with self.subTest(value=value):
                self.assertIsNone(number(value))
        self.assertEqual(number("0"), 0)


if __name__ == "__main__":
    unittest.main()
