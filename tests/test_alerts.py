import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"custom_components/nio"))
from nio_core.alerts import tyre_alert


class TyreAlertTests(unittest.TestCase):
    def test_no_invented_manufacturer_threshold(self):
        self.assertIsNone(tyre_alert({},0,0))
        self.assertIsNone(tyre_alert({},3,2))
        self.assertIsNone(tyre_alert({},2,3))

    def test_missing_is_not_normal(self):
        data={"tyre_status":{"front_left_wheel_press_bar":2.4}}
        self.assertIsNone(tyre_alert(data,2,3))
        data["tyre_status"]["front_left_wheel_press_bar"]=1.8
        self.assertTrue(tyre_alert(data,2,3))

    def test_zero_and_four_corner_boundaries(self):
        fields=[c+"_wheel_press_bar" for c in ("front_left","front_right","rear_left","rear_right")]
        data={"tyre_status":dict.fromkeys(fields,2)}
        self.assertFalse(tyre_alert(data,2,3))
        data["tyre_status"][fields[0]]=3
        self.assertFalse(tyre_alert(data,2,3))
        data["tyre_status"][fields[0]]=0
        self.assertTrue(tyre_alert(data,2,3))


if __name__=="__main__":
    unittest.main()
