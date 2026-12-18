import sys
import unittest
from pathlib import Path
from urllib.parse import parse_qsl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from nio_core.controls import control_request, control_response, e2e_sign_data
from nio_core.signing import compute_signature

QUERY = "app_id=10001&app_ver=6.4.0&device_id=same&field=soc&timestamp=1&sign=old"


class ControlTests(unittest.TestCase):
    def test_official_form_endpoint_and_sign(self):
        path, query, body = control_request("lock", "own", QUERY, "test", "Bearer token", timestamp=1800000000)
        self.assertEqual(path, "/api/1/vehicle/own/command/lock_doors")
        self.assertEqual(dict(parse_qsl(body)), {"device_id":"same", "operation_confirmed":"true"})
        pairs = parse_qsl(query)
        self.assertEqual(dict(pairs)["sign"], compute_signature("POST", path, [*pairs, *parse_qsl(body)], "test", "Bearer token"))
        for key in ("device_id", "field", "vehicle_id"):
            self.assertNotIn(key, dict(pairs))

    def test_findme_does_not_send_unrelated_parameters(self):
        path, query, body = control_request("findme", "own", QUERY, "test", "Bearer token", timestamp=1)
        self.assertTrue(path.endswith("/findme"))
        self.assertEqual(dict(parse_qsl(body)), {"device_id":"same"})
        self.assertNotIn("pin_code", query)

    def test_temperature_bounds(self):
        for temperature in (18, 22.5, 30):
            _, _, body = control_request("climate_on", "own", QUERY, "test", "Bearer token", timestamp=1, temperature=temperature)
            self.assertEqual(float(dict(parse_qsl(body))["temperature"]), temperature)
        for temperature in (None, -1, 31, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                control_request("climate_on", "own", QUERY, "test", "Bearer token", timestamp=1, temperature=temperature)
        with self.assertRaises(ValueError):
            control_request("climate_off", "own", QUERY, "test", "Bearer token", timestamp=1, temperature=20)

    def test_no_arbitrary_command_path_or_missing_account(self):
        for action in ("../lock", "rvs_exe_findme", "", "drop_table"):
            with self.assertRaises(ValueError):
                control_request(action, "own", QUERY, "test", "Bearer token", timestamp=1)
        with self.assertRaises(ValueError):
            control_request("lock", "../other", QUERY, "test", "Bearer token", timestamp=1)
        with self.assertRaises(ValueError):
            control_request("lock", "own", QUERY, "test", "raw-token", timestamp=1)

    def test_pin_requires_key_and_is_in_form_only(self):
        with self.assertRaises(ValueError):
            control_request("lock", "own", QUERY, "test", "Bearer token", timestamp=1, encrypted_pin="cipher")
        _, query, body = control_request("lock", "own", QUERY, "test", "Bearer token", timestamp=1,
                                         encrypted_pin="cipher", key_id="synthetic-key")
        self.assertNotIn("cipher", query)
        self.assertEqual(dict(parse_qsl(body))["pin_code"], "cipher")

    def test_acceptance_is_not_execution_success(self):
        result = control_response({"result_code":"success", "data":{"command_id":"cmd"}}, 200)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["command_id"], "cmd")
        self.assertEqual(control_response({"result_code":"success", "data":{"result_status":"success"}}, 200)["status"], "succeeded")
        self.assertEqual(control_response({"result_code":"success", "data":{"result_status":"failed"}}, 200)["status"], "failed")

    def test_official_authorization_and_risk_fail_closed(self):
        for code in ("pin_required", "key_not_found", "cert_expired"):
            self.assertEqual(control_response({"result_code":code}, 403)["status"], "authorization_required")
        for code in ("captcha_required", "risk_control", "too_many_requests"):
            self.assertEqual(control_response({"result_code":code}, 403)["status"], "blocked")
        self.assertEqual(control_response({"result_code":"invalid_param"}, 400)["status"], "rejected")
        self.assertEqual(control_response([], 200)["status"], "unknown")

    def test_e2e_fields_are_in_form_and_covered_by_sign(self):
        fields = {"start_time": "1797585000000", "cert_sid": "abcd1234", "sig_val": "c3ludGhldGlj"}
        path, query, body = control_request("lock", "own", QUERY, "test", "Bearer token",
                                            timestamp=1800000000, e2e_fields=fields)
        form = dict(parse_qsl(body))
        for key, value in fields.items():
            self.assertEqual(form[key], value)
        pairs = parse_qsl(query)
        self.assertEqual(dict(pairs)["sign"],
                         compute_signature("POST", path, [*pairs, *parse_qsl(body)], "test", "Bearer token"))
        self.assertNotIn("sig_val", query)

    def test_e2e_sign_data_format(self):
        self.assertEqual(e2e_sign_data("lock", "veh1", "1797585000000"),
                         "veh1:rvs_set_doorlock|1|1797585000000")
        self.assertEqual(e2e_sign_data("unlock", "veh1", "1797585000000"),
                         "veh1:rvs_set_doorlock|0|1797585000000")
        self.assertEqual(e2e_sign_data("unlock_start", "veh1", "1797585000000"),
                         "veh1:rvs_set_doorlock|0|1797585000000")
        self.assertIsNone(e2e_sign_data("findme", "veh1", "1797585000000"))
        self.assertIsNone(e2e_sign_data("climate_on", "veh1", "1797585000000"))

    def test_unlock_endpoint_confirmed_and_e2e_value_zero(self):
        path, query, body = control_request("unlock", "own", QUERY, "test", "Bearer token",
                                            timestamp=1800000000,
                                            e2e_fields={"start_time": "1", "cert_sid": "ab", "sig_val": "c"})
        self.assertEqual(path, "/api/1/vehicle/own/command/unlock_all_doors")
        form = dict(parse_qsl(body))
        self.assertEqual(form["operation_confirmed"], "true")
        self.assertEqual(form["device_id"], "same")

    def test_unlock_start_uses_official_unlock_immo_form(self):
        fields = {"start_time": "1797585000000", "cert_sid": "abcd1234", "sig_val": "c3ludGhldGlj"}
        path, query, body = control_request(
            "unlock_start", "own", QUERY, "test", "Bearer token",
            timestamp=1800000000, key_id="synthetic-key", encrypted_pin="cipher",
            e2e_fields=fields,
        )
        self.assertEqual(path, "/api/1/vehicle/own/command/unlock_immo")
        form = dict(parse_qsl(body))
        self.assertEqual(form["operation_confirmed"], "true")
        self.assertEqual(form["pin_code_key_id"], "synthetic-key")
        self.assertNotIn("key_id", form)
        self.assertEqual(form["pin_code"], "cipher")
        self.assertEqual(form["cert_sid"], "abcd1234")
        pairs = parse_qsl(query)
        self.assertEqual(
            dict(pairs)["sign"],
            compute_signature("POST", path, [*pairs, *parse_qsl(body)], "test", "Bearer token"),
        )

    def test_running_status_is_dispatch_not_execution_proof(self):
        result = control_response({"result_code": "success",
                                   "data": {"command_id": "cmd", "status": "running"}}, 200)
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(result["vehicle_status"], "running")
        self.assertEqual(result["command_id"], "cmd")


if __name__ == "__main__":
    unittest.main()
