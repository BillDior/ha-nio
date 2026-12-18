import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components/nio"))
from orders import aggregate, merge_into_ledger


class OrderRankingTests(unittest.TestCase):
    def test_ranking_counts_and_cost(self):
        raw = [
            {"orderNo":"1", "orderType":"pe_shaman_change", "resourceAddress":"A", "priceCash":20},
            {"orderNo":"2", "orderType":"pe_shaman_change", "resourceAddress":"B", "priceCash":10},
            {"orderNo":"3", "orderType":"pe_shaman_change", "resourceAddress":"A", "priceCash":15},
            {"orderNo":"4", "orderType":"pe_shaman_change", "resourceAddress":"B", "orderStatusName":"已取消"},
            {"orderNo":"5", "orderType":"nsom_so_maintenance", "resourceAddress":"B", "priceCash":80},
        ]
        ledger, _ = merge_into_ledger({}, raw)
        result = aggregate(ledger)
        self.assertEqual(result["swap_top_station"], "A")
        self.assertEqual(result["swap_station_ranking"], [
            {"station":"A", "count":2, "cost":35}, {"station":"B", "count":1, "cost":10},
        ])

    def test_cancelled_update_rederives_rank(self):
        ledger, _ = merge_into_ledger({}, [{"orderNo":"1", "orderType":"pe_shaman_change", "resourceAddress":"A"}])
        ledger, _ = merge_into_ledger(ledger, [{"orderNo":"1", "orderType":"pe_shaman_change", "resourceAddress":"A", "orderStatusName":"已取消"}])
        self.assertIsNone(aggregate(ledger)["swap_top_station"])
        self.assertEqual(aggregate(ledger)["swap_station_ranking"], [])

    def test_debug_and_unknown_station_not_fabricated(self):
        ledger, _ = merge_into_ledger({}, [{"orderNo":"1", "orderType":"pe_shaman_change"}])
        debug, _ = merge_into_ledger({}, [{"orderNo":"debug", "orderType":"pe_shaman_change", "resourceAddress":"B"}])
        ledger["debug"] = {**debug["debug"], "debug":True}
        self.assertEqual(aggregate(ledger)["swap_station_ranking"], [])
        self.assertEqual(aggregate(ledger, include_debug=True)["swap_top_station"], "B")


if __name__ == "__main__":
    unittest.main()
