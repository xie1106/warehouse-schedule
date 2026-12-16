import unittest
from copy import deepcopy
from scripts.heatmap_stock import merge_inventory, render_inventory
from update_heatmap import replace_data, extract_data


class InventoryTests(unittest.TestCase):
    def setUp(self):
        self.old = {"ALL_DATA": {"30d": {"A": {"05": {"06": {"1": 7}}}}},
                    "SKU_DETAIL": {"A-05-06-1": [{"s": "S1", "i": "I1", "n": "shirt", "k": 99, "q": 7}]},
                    "STYLES": {"I1": {"name": "shirt", "inv": 99, "30d": 7}}, "COOCCUR": {"I1": []}}

    def row(self, identity, code, sku, qty):
        return {"pack_item_id": identity, "bin": code, "sku_id": sku, "qty": qty,
                "pack_type": "Bin", "wh_id": 1, "wms_co_id": None}

    def test_replaces_stock_aggregates_batches_and_preserves_outbound(self):
        before = deepcopy(self.old)
        rows = [self.row(1, "A-5-6-1", "S1", 2), self.row(2, "A-05-06-1", "S1", 3),
                self.row(3, "E-02-08-1-2", "S2", 4), self.row(4, "M-1-1", "S3", 100)]
        data, current, meta = merge_inventory(self.old, rows, {"S2": {"i_id": "I2", "category": "coat"}}, "now")
        self.assertEqual(self.old, before)
        self.assertEqual(data["SKU_DETAIL"]["A-05-06-1"][0]["k"], 5)
        self.assertEqual(data["SKU_DETAIL"]["A-05-06-1"][0]["q"], 7)
        self.assertEqual(meta["qty"], 9)
        self.assertEqual(meta["excluded_area_qty"], {"M": 100})
        self.assertEqual(meta["special_bin_count"], 1)
        self.assertFalse(data["STYLES"]["I2"]["history_available"])
        self.assertIsNone(data["SKU_DETAIL"]["E-02-08-1-2"][0]["q"])
        self.assertEqual(sum(s["inv"] for s in data["STYLES"].values()), 9)

    def test_missing_old_inventory_becomes_zero_and_render_is_idempotent(self):
        data, current, meta = merge_inventory(self.old, [self.row(1, "A-01-01-1", "NEW", 3)], {}, "now")
        self.assertEqual(data["SKU_DETAIL"]["A-05-06-1"][0]["k"], 0)
        self.assertEqual(data["STYLES"]["I1"]["inv"], 0)
        original = '<body><script>const ALL_DATA={"30d":{"A":{"05":{"06":{"1":7}}}}};const SKU_DETAIL={};const STYLES={};const COOCCUR={"I1":[]};</script></body>'
        first = render_inventory(original, data, current, meta, replace_data)
        second = render_inventory(first, data, current, meta, replace_data)
        self.assertEqual(first, second)
        self.assertEqual(extract_data(first)["ALL_DATA"], self.old["ALL_DATA"])
        self.assertEqual(extract_data(first)["COOCCUR"], self.old["COOCCUR"])

    def test_rejects_duplicate_id_and_mixed_warehouse(self):
        row = self.row(1, "A-01-01-1", "S", 3)
        for rows in ([row, row], [{**row, "wh_id": 4}], [{**row, "wms_co_id": 999}]):
            with self.assertRaises(Exception):
                merge_inventory(self.old, rows, {}, "now")


if __name__ == '__main__':
    unittest.main()
