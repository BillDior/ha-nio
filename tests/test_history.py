import json
import sys
import unittest
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from nio_core.history import (
    MAX_JOURNEYS, MAX_POINTS, append_point, calibration_report, daily_history, driving_segments, fit_consumption_model,
    history_summary, merge_journey, normalize_journey, observed_daily_distance,
    predict_consumption, telemetry_point,
)

BASE = 1797600000


def point(index, **changes):
    result = {"time": BASE + index * 300, "mileage_time": BASE + index * 300,
              "received_time": BASE + index * 300 + 10, "soc": 90 - index,
              "mileage": 1000 + index * 5, "state": 1, "charge_state": 0,
              "swapping": False, "temperature": 20}
    result.update(changes)
    return result


class HistoryTests(unittest.TestCase):
    def test_normalize_point_and_private_data(self):
        data = {"vehicle_id": "private", "soc_status": {"soc": 0, "sample_time": BASE * 1000, "charge_state": 0},
                "exterior_status": {"mileage": 0, "sample_time": BASE * 1000, "vehicle_state": 2},
                "special_status": {"swapping": False}, "_nio_fetched_at": (BASE + 10) * 1000}
        result = telemetry_point(data)
        self.assertEqual(result["soc"], 0)
        self.assertEqual(result["mileage"], 0)
        self.assertNotIn("vehicle_id", result)
        self.assertNotIn("latitude", result)
        self.assertIsNone(result["temperature"])
        self.assertIsNone(telemetry_point({}))

    def test_missing_invalid_soc_and_time(self):
        for soc in (None, "unknown", float("nan"), -1, 101):
            self.assertIsNone(telemetry_point({"soc_status": {"soc": soc, "sample_time": BASE},
                "exterior_status": {"mileage": 50, "sample_time": BASE}}))

    def test_dedup_and_out_of_order(self):
        points = []
        self.assertTrue(append_point(points, point(1)))
        self.assertFalse(append_point(points, point(1)))
        self.assertFalse(append_point(points, point(0)))
        self.assertFalse(append_point(points, None))
        self.assertEqual(len(points), 1)

    def test_event_with_cached_soc_breaks_segment(self):
        points = [point(0)]
        self.assertTrue(append_point(points, point(0, charge_state=1)))
        append_point(points, point(1))
        self.assertEqual(driving_segments(points, 75), [])

    def test_bounds_and_input_copy(self):
        points = [point(index) for index in range(MAX_POINTS)]
        new = point(MAX_POINTS)
        append_point(points, new)
        new["soc"] = 0
        self.assertEqual(len(points), MAX_POINTS)
        self.assertEqual(points[-1]["soc"], 90 - MAX_POINTS)

    def test_measured_energy_and_units(self):
        result = driving_segments([point(0), point(1)], 75)[0]
        self.assertEqual(result["energy_kwh"], 0.75)
        self.assertEqual(result["consumption_kwh_100km"], 15)
        self.assertEqual(result["speed_kmh"], 60)
        self.assertEqual(result["distance_km"], 5)

    def test_capacity_missing_never_invented(self):
        result = driving_segments([point(0), point(1)], None)[0]
        self.assertIsNone(result["energy_kwh"])
        self.assertIsNone(result["consumption_kwh_100km"])
        result = history_summary([point(0), point(1)], [], None, datetime.now(timezone.utc), timezone(timedelta(hours=8)))
        self.assertIsNone(result["measured_consumption"])
        self.assertEqual(result["consumption_segment_count"], 0)

    def test_charging_swap_and_unknown_flags_excluded(self):
        for changes in ({"charge_state": 1}, {"charge_state": None}, {"swapping": True}, {"swapping": None}):
            self.assertEqual(driving_segments([point(0), point(1, **changes)], 75), [])

    def test_stale_samples_and_different_clocks_excluded(self):
        for changes in ({"mileage_time": BASE + 1000}, {"received_time": BASE + 6000},
                        {"received_time": None}, {"received_time": BASE - 100}):
            self.assertEqual(driving_segments([point(0), point(1, **changes)], 75), [])

    def test_gaps_soc_increase_stationary_and_speed(self):
        for after in (point(1, time=BASE + 1900), point(1, soc=91), point(1, mileage=1000),
                      point(1, mileage=999), point(1, mileage=1100), point(1, soc=0)):
            self.assertEqual(driving_segments([point(0), after], 75), [])
        self.assertEqual(driving_segments([point(0, state=2), point(1, state=2)], 75), [])

    def test_daily_distance_is_observed_only(self):
        now = datetime.fromtimestamp(BASE + 600, timezone.utc)
        self.assertEqual(observed_daily_distance([point(0), point(1), point(2)], now, timezone(timedelta(hours=8))), 10)
        self.assertIsNone(observed_daily_distance([point(0)], now, timezone(timedelta(hours=8))))
        self.assertIsNone(observed_daily_distance([point(0), point(1, mileage_time=BASE + 3600)], now, timezone(timedelta(hours=8))))

    def test_daily_history_preserves_missing_energy_and_distance(self):
        rows = daily_history([point(0), point(1)], None, timezone(timedelta(hours=8)))
        self.assertEqual(rows[0]["distance_km"], 5)
        self.assertIsNone(rows[0]["energy_kwh"])
        self.assertEqual(rows[0]["samples"], 2)
        rows = daily_history([point(0)], 100, timezone(timedelta(hours=8)))
        self.assertIsNone(rows[0]["distance_km"])
        self.assertIsNone(rows[0]["energy_kwh"])
        self.assertEqual(daily_history([point(0),point(1)],100,timezone(timedelta(hours=8)))[0]["energy_kwh"],1)

    def test_daily_midnight_does_not_assign_full_crossing_trip(self):
        midnight = datetime(2026, 12, 18, 16, 0, tzinfo=timezone.utc).timestamp()
        a = point(0, mileage_time=midnight - 60)
        b = point(1, mileage_time=midnight + 60)
        self.assertIsNone(observed_daily_distance([a, b], datetime.fromtimestamp(midnight + 300, timezone.utc), timezone(timedelta(hours=8))))

    def test_journey_uses_odometer_not_different_distance_field(self):
        raw = {"trip_id": "synthetic", "start_time": BASE, "end_time": BASE + 600,
               "trip_odometer": 2.5, "distance": 2500, "private_token": "not-copied"}
        normalized = normalize_journey(raw)
        self.assertEqual(normalized["distance_km"], 2.5)
        self.assertNotIn("private_token", normalized)
        self.assertEqual(normalized["duration_minutes"], 10)
        self.assertIsNone(normalize_journey({}))
        self.assertIsNone(normalize_journey({**raw, "end_time": BASE - 1}))

    def test_journey_merge_restore_and_retention(self):
        journeys = []
        for index in range(MAX_JOURNEYS + 1):
            merge_journey(journeys, {"trip_id": str(index), "start_time": index, "end_time": index + 1})
        self.assertEqual(len(journeys), MAX_JOURNEYS)
        self.assertFalse(merge_journey(journeys, journeys[-1]))
        self.assertTrue(merge_journey(journeys, {**journeys[-1], "distance_km": 7}))
        self.assertEqual(journeys, json.loads(json.dumps(journeys)))

    def test_model_requires_samples_and_known_temperature(self):
        segments = driving_segments([point(index) for index in range(10)], 75)
        self.assertIsNone(fit_consumption_model(segments))
        segments = driving_segments([point(index, temperature=None) for index in range(20)], 75)
        self.assertIsNone(fit_consumption_model(segments))

    def test_model_weights_roundtrip_and_prediction(self):
        samples = [{"speed_kmh": 40 + index * 2, "temperature_c": 10 + index,
                    "consumption_kwh_100km": 15 + index * 0.1} for index in range(20)]
        model = fit_consumption_model(samples)
        self.assertEqual(model["sample_count"], 20)
        restored = json.loads(json.dumps(model))
        self.assertAlmostEqual(predict_consumption(restored, 60, 20), 16, delta=0.2)
        self.assertIsNone(predict_consumption(restored, 130, 20))
        self.assertIsNone(predict_consumption(restored, 60, -10))
        self.assertIsNone(predict_consumption(restored, None, 20))
        self.assertIsNone(predict_consumption(None, 60, 20))

    def test_calibration_uses_held_out_future_rows(self):
        samples = [{"speed_kmh":40+(index%10)*2,"temperature_c":10+(index%10),
                    "consumption_kwh_100km":15+(index%10)*0.1} for index in range(48)]
        report=calibration_report(samples)
        self.assertEqual(report["status"],"chronological_holdout")
        self.assertEqual(report["validation_count"],12)
        self.assertLess(report["validation_mae"],0.1)
        self.assertIsNotNone(report["empirical_90_error"])
        self.assertEqual(calibration_report(samples[:20])["status"],"insufficient_samples")
        for row in samples[36:]:row["temperature_c"]=80
        self.assertEqual(calibration_report(samples)["status"],"outside_training_range")

    def test_identical_features_are_stable(self):
        samples = [{"speed_kmh": 60, "temperature_c": 20, "consumption_kwh_100km": 15} for _ in range(15)]
        model = fit_consumption_model(samples)
        self.assertAlmostEqual(predict_consumption(model, 60, 20), 15)
        self.assertAlmostEqual(model["training_rmse"], 0)

    def test_summary_weighted_by_distance(self):
        points = [point(0), point(1), point(2, mileage=1020, time=BASE + 900,
                                                 mileage_time=BASE + 900, received_time=BASE + 910)]
        before = deepcopy(points)
        summary = history_summary(points, [], 75, datetime.fromtimestamp(BASE + 600, timezone.utc), timezone(timedelta(hours=8)))
        self.assertAlmostEqual(summary["measured_consumption"], 7.5)
        self.assertEqual(points, before)
        self.assertIsNone(summary["predicted_consumption"])
        self.assertEqual(summary["model_status"], "collecting")


if __name__ == "__main__":
    unittest.main()
