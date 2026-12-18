import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from urllib.parse import parse_qsl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from nio_core.account import LOGIN_PATH, SMS_PATH, account_request, token_data
from nio_core.signing import compute_signature

PROFILE = {"query": {"app_id": "10001", "app_ver": "6.4.0", "device_id": "same-device", "lang": "zh-CN"},
           "form": {"mobile": "synthetic-encrypted-mobile", "client_id": "synthetic-client", "device_id": "same-device",
                    "terminal": "synthetic-terminal", "country_code": "86", "classifier": "login"}}
QUERY = "app_id=10001&app_ver=6.4.0&device_id=same-device&timestamp=100&field=soc&field=tyre"


class AccountTests(unittest.TestCase):
    def test_sms_signs_query_and_form_without_authorization(self):
        original = deepcopy(PROFILE)
        path, query, body = account_request(PROFILE, QUERY, "test-secret", timestamp=1800000000)
        self.assertEqual(path, SMS_PATH)
        pairs = parse_qsl(query)
        form = parse_qsl(body)
        self.assertEqual(dict(pairs)["sign"], compute_signature("POST", path, [*pairs, *form], "test-secret", ""))
        self.assertEqual(dict(form)["mobile"], PROFILE["form"]["mobile"])
        self.assertNotIn("verification_code", dict(form))
        self.assertEqual(PROFILE, original)

    def test_login_keeps_ciphertext_and_removes_classifier(self):
        path, query, body = account_request(PROFILE, QUERY, "test", timestamp=1800000000, verification_code="012345")
        self.assertEqual(path, LOGIN_PATH)
        self.assertEqual(dict(parse_qsl(body))["verification_code"], "012345")
        self.assertNotIn("classifier", dict(parse_qsl(body)))
        self.assertEqual(dict(parse_qsl(body))["mobile"], PROFILE["form"]["mobile"])

    def test_new_nonce_and_timestamp(self):
        a = account_request(PROFILE, QUERY, "test", timestamp=1800000000)
        b = account_request(PROFILE, QUERY, "test", timestamp=1800000001)
        aq, bq = dict(parse_qsl(a[1])), dict(parse_qsl(b[1]))
        self.assertNotEqual(aq["nonce"], bq["nonce"])
        self.assertEqual(len(aq["nonce"]), 32)
        self.assertNotEqual(aq["sign"], bq["sign"])
        self.assertEqual(bq["timestamp"], "1800000001")

    def test_mismatched_identity_is_rejected(self):
        for key in ("app_id", "app_ver", "device_id"):
            profile = deepcopy(PROFILE)
            profile["query"][key] = "other"
            with self.assertRaises(ValueError):
                account_request(profile, QUERY, "test", timestamp=1)
        profile = deepcopy(PROFILE)
        profile["form"]["device_id"] = "other"
        with self.assertRaises(ValueError):
            account_request(profile, QUERY, "test", timestamp=1)

    def test_incomplete_profile_is_rejected(self):
        for value in ({}, {"query": []}, {"query": {}, "form": {}}):
            with self.assertRaises(ValueError):
                account_request(value, QUERY, "test", timestamp=1)
        for key in ("mobile", "client_id", "device_id", "terminal", "country_code", "classifier"):
            profile = deepcopy(PROFILE)
            del profile["form"][key]
            with self.assertRaises(ValueError):
                account_request(profile, QUERY, "test", timestamp=1)

    def test_invalid_codes(self):
        for code in ("", "12345", "1234567", "abcdef", "１２３４５６", "123 45"):
            with self.assertRaises(ValueError):
                account_request(PROFILE, QUERY, "test", timestamp=1, verification_code=code)

    def test_current_access_token_not_kicked_token(self):
        payload = {"data": {"access_token": "new-main", "refresh_token": "new-refresh", "access_expires_at": 1800000000},
                   "kicked_token": [{"access_token": "revoked"}]}
        data = token_data(payload)
        self.assertEqual(data["token"], "new-main")
        self.assertEqual(data["refresh_token"], "new-refresh")
        self.assertEqual(data["access_expires_at"], 1800000000)
        self.assertNotIn("kicked_token", data)
        self.assertEqual(data, json.loads(json.dumps(data)))

    def test_invalid_token_response(self):
        for payload in ({}, {"data": []}, {"data": {"access_token": ""}}, {"data": {"access_token": 3}}):
            with self.assertRaises(ValueError):
                token_data(payload)


if __name__ == "__main__":
    unittest.main()
