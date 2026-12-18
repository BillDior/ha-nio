import ast
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "nio"
sys.path.insert(0, str(ROOT))
from nio_core.models import sample_datetime
from nio_core.alerts import tyre_alert
from nio_core.push import extract_navi


class Description:
    def __init__(self, **fields):
        self.__dict__.update(fields)


def load_extractors(filename, assignment, extra):
    tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    body += [node for node in tree.body if isinstance(node, ast.AnnAssign)
             and isinstance(node.target, ast.Name) and node.target.id == assignment]
    namespace = {"Any": object, "Callable": object, "sample_datetime": sample_datetime, "tyre_alert":tyre_alert,
                 "extract_navi": extract_navi,
                 "NioSensorDescription": Description, "NioBinarySensorDescription": Description,
                 "SensorDeviceClass": SimpleNamespace(**{name: name for name in
                    ("BATTERY", "DISTANCE", "ENUM", "POWER", "TEMPERATURE", "PRESSURE", "TIMESTAMP")}),
                 "BinarySensorDeviceClass": SimpleNamespace(**{name: name for name in
                    ("MOVING", "DOOR", "WINDOW", "LOCK", "BATTERY_CHARGING", "CONNECTIVITY", "PROBLEM")}),
                 "SensorStateClass": SimpleNamespace(MEASUREMENT="measurement", TOTAL_INCREASING="total_increasing"),
                 "EntityCategory": SimpleNamespace(DIAGNOSTIC="diagnostic"),
                 "UnitOfLength": SimpleNamespace(KILOMETERS="km"),
                 "UnitOfPower": SimpleNamespace(KILO_WATT="kW"),
                 "UnitOfPressure": SimpleNamespace(BAR="bar"),
                 "UnitOfTemperature": SimpleNamespace(CELSIUS="°C"), "PERCENTAGE": "%",
                 "datetime": datetime, "timezone": timezone,
                 "NioConfigEntry": object, "ConfigEntry": object, "DOOR_CLOSED": 1, "LOCK_LOCKED": 1,
                 "DOOR_AJAR_FIELDS": ["door_ajar_front_left_status", "door_ajar_front_right_status",
                                      "door_ajar_rear_left_status", "door_ajar_rear_right_status", "tailgate_ajar_status"],
                 "WINDOW_POSN_FIELDS": ["win_front_left_posn", "win_front_right_posn",
                                         "win_rear_left_posn", "win_rear_right_posn"]}
    namespace.update(extra)
    module = ast.Module(body=body, type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), filename, "exec"), namespace)
    return namespace


class PanoramaAdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sensor_ns = load_extractors("sensor.py", "SENSORS", {})
        cls.binary_ns = load_extractors("binary_sensor.py", "BINARY_SENSORS", {})
        cls.sensors = {desc.key: desc for desc in cls.sensor_ns["SENSORS"]}
        cls.binaries = {desc.key: desc for desc in cls.binary_ns["BINARY_SENSORS"]}

    def test_unique_keys(self):
        self.assertEqual(len(self.sensors), len(self.sensor_ns["SENSORS"]))
        self.assertEqual(len(self.binaries), len(self.binary_ns["BINARY_SENSORS"]))

    def test_translations_cover_every_entity(self):
        import json
        for path in (ROOT / "strings.json", ROOT / "translations/en.json", ROOT / "translations/zh-Hans.json"):
            entity = json.loads(path.read_text(encoding="utf-8"))["entity"]
            self.assertFalse(set(self.sensors) - entity["sensor"].keys(), str(path))
            self.assertFalse(set(self.binaries) - entity["binary_sensor"].keys(), str(path))

    def test_new_window_and_mode_fields(self):
        self.assertEqual(self.sensors["window_position_front_left"].value_fn(
            {"window_status": {"win_front_left_posn": 25}}), 25)
        self.assertEqual(self.sensors["sunroof_position"].value_fn(
            {"window_status": {"sun_roof_posn": 0}}), 0)
        self.assertIsNone(self.sensors["driving_mode"].value_fn({}))
        self.assertEqual(self.sensors["driving_mode"].value_fn({"exterior_status": {"vehl_mode": 3}}), 3)
        self.assertEqual(self.sensors["battery_preheat_state"].value_fn(
            {"heating_status": {"hv_batt_pre_sts": 0}}), 0)

    def test_four_tyre_temperatures_and_units(self):
        for corner in ("front_left", "front_right", "rear_left", "rear_right"):
            desc = self.sensors[f"tyre_temperature_{corner}"]
            self.assertEqual(desc.native_unit_of_measurement, "°C")
            self.assertEqual(desc.value_fn({"tyre_status": {f"{corner}_wheel_temp": 0}}), 0)
            self.assertIsNone(desc.value_fn({}))

    def test_charging_missing_and_zero(self):
        for key, field, unit in (("charging_current", "charging_current", "A"),
                                  ("charging_voltage", "charging_voltage", "V"),
                                  ("charging_limit", "max_soc", "%")):
            desc = self.sensors[key]
            self.assertEqual(desc.native_unit_of_measurement, unit)
            self.assertEqual(desc.value_fn({"soc_status": {field: 0}}), 0)
            self.assertIsNone(desc.value_fn({}))

    def test_fetch_and_sample_are_independent(self):
        data = {"_nio_fetched_at": 1800000000000, "tyre_status": {"sample_time": 1799990000000}}
        fetched = self.sensors["last_fetch_time"].value_fn(data)
        sampled = self.sensors["tyre_sample_time"].value_fn(data)
        self.assertGreater(fetched, sampled)
        self.assertEqual(sampled.tzinfo, timezone.utc)
        self.assertIsNone(self.sensors["soc_sample_time"].value_fn({}))

    def test_invalid_sample(self):
        for value in (None, 0, "unknown", float("nan"), float("inf")):
            self.assertIsNone(self.sensors["soc_sample_time"].value_fn({"soc_status": {"sample_time": value}}))

    def test_seat_heating_missing_is_not_off(self):
        self.assertIsNone(self.sensors["seat_heat_front_left"].value_fn({}))
        self.assertEqual(self.sensors["seat_heat_front_left"].value_fn(
            {"heating_status": {"seat_heat_frnt_le_sts": 0}}), 0)

    def test_door_partial_does_not_mean_all_closed(self):
        check = self.binaries["door"].value_fn
        self.assertIsNone(check({}))
        self.assertIsNone(check({"door_status": {"door_ajar_front_left_status": 1}}))
        self.assertTrue(check({"door_status": {"door_ajar_front_left_status": 0}}))
        self.assertFalse(check({"door_status": dict.fromkeys(self.binary_ns["DOOR_AJAR_FIELDS"], 1)}))

    def test_window_partial_does_not_mean_all_closed(self):
        check = self.binaries["window"].value_fn
        self.assertIsNone(check({"window_status": {"win_front_left_posn": 0}}))
        self.assertTrue(check({"window_status": {"win_front_left_posn": 25}}))
        self.assertFalse(check({"window_status": dict.fromkeys(self.binary_ns["WINDOW_POSN_FIELDS"], 0)}))

    def test_individual_door_semantics(self):
        for key in (*self.binary_ns["DOOR_AJAR_FIELDS"], "engine_hood_ajar_status", "second_charge_port_ajar_status"):
            check = self.binaries[key].value_fn
            self.assertIsNone(check({}))
            self.assertFalse(check({"door_status": {key: 1}}))
            self.assertTrue(check({"door_status": {key: 0}}))

    def test_connections_unknown_and_off(self):
        for key in ("cdc_connected", "adc_connected"):
            check = self.binaries[key].value_fn
            self.assertIsNone(check({}))
            self.assertEqual(check({"connection_status": {key: False}}), False)
            self.assertEqual(check({"connection_status": {key: True}}), True)

    def test_guid_persisted_for_create_reauth_and_options(self):
        tree = ast.parse((ROOT / "config_flow.py").read_text(encoding="utf-8"))
        flow = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "NioConfigFlow")
        apply = next(node for node in flow.body if isinstance(node, ast.FunctionDef) and node.name == "_apply_credentials")
        apply.decorator_list = []
        module = ast.parse("from __future__ import annotations")
        module.body.extend([next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_clean"), apply])
        ns = {name: value for name, value in (
            ("CONF_TOKEN", "token"), ("CONF_USER_GUID", "user_guid"), ("CONF_USER_AGENT", "user_agent"),
            ("CONF_SIGN_SECRET", "sign_secret"), ("CONF_CAPTURE", "capture"))}
        exec(compile(ast.fix_missing_locations(module), "config_flow", "exec"), ns)
        entry = SimpleNamespace(data={"token": "old", "user_guid": "same-device"})
        result, error = ns["_apply_credentials"](entry, {"token": "new", "user_guid": " new-device "})
        self.assertIsNone(error)
        self.assertEqual(result["user_guid"], "new-device")
        self.assertEqual(entry.data["user_guid"], "same-device")
        self.assertEqual(ns["_apply_credentials"](entry, {"token": "new"})[0]["user_guid"], "same-device")
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Name) and node.func.id == "_async_validate"]
        self.assertEqual(len(calls), 4)
        self.assertTrue(all(any(arg.arg == "user_guid" for arg in call.keywords) for call in calls))
        self.assertIn('"user_guid"', (ROOT / "diagnostics.py").read_text(encoding="utf-8"))
        self.assertIn('"account_profile"', (ROOT / "diagnostics.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
