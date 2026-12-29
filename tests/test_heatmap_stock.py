import unittest
import json
from datetime import datetime
from pathlib import Path
import tempfile
from copy import deepcopy
from scripts.heatmap_stock import merge_inventory, render_inventory
from update_heatmap import replace_data, extract_data, sync_inventory, STOCK, TZ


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

    def test_missing_metadata_keeps_actual_stock_and_flags_once_per_sku(self):
        rows = [self.row(1, "A-05-06-1", "S1", 3), self.row(2, "B-01-01-1", "NEW", 2),
                self.row(3, "B-01-01-2", "NEW", 4)]
        data, current, meta = merge_inventory(self.old, rows, {}, "now")
        self.assertEqual(meta["qty"], 9)
        self.assertEqual(meta["missing_metadata_sku_count"], 2)
        self.assertEqual(meta["missing_metadata_qty"], 9)
        self.assertEqual(data["SKU_DETAIL"]["A-05-06-1"][0]["i"], "I1")
        self.assertEqual(data["SKU_DETAIL"]["A-05-06-1"][0]["q"], 7)
        new = next(r for r in current if r["s"] == "NEW")
        self.assertTrue(new["metadata_missing"])
        self.assertEqual(new["name"], "资料待补")
        self.assertEqual(new["i"], "NEW")
        self.assertFalse(data["STYLES"]["NEW"]["history_available"])

    def test_sync_publishes_missing_metadata_but_rejects_api_errors(self):
        from scripts.jst_client import SyncError
        stock = self.row(2, "B-01-01-1", "NEW", 2)
        class FakeClient:
            fail = False
            stock_calls = 0
            def call(self, path, biz):
                if path == STOCK:
                    self.stock_calls += 1
                    return {"data": {"data": [stock] if self.stock_calls == 1 else []}}
                if self.fail:
                    raise SyncError("API failed")
                return {"data": {"datas": [], "has_next": False}}
        original = '<body><script>' + ''.join('const '+key+'='+json.dumps(value)+';' for key, value in self.old.items()) + '</script></body>'
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory) / 'stock.html'
            page.write_text(original, encoding='utf-8')
            meta = sync_inventory(FakeClient(), page, datetime.now(TZ))
            updated = page.read_text(encoding='utf-8')
            self.assertEqual(meta['missing_metadata_qty'], 2)
            self.assertEqual(extract_data(updated)['ALL_DATA'], self.old['ALL_DATA'])
            self.assertEqual(extract_data(updated)['COOCCUR'], self.old['COOCCUR'])
            self.assertIn('商品资料待补：1 个SKU、2 件', updated)
            client = FakeClient()
            client.fail = True
            before = page.read_bytes()
            with self.assertRaises(SyncError):
                sync_inventory(client, page, datetime.now(TZ))
            self.assertEqual(page.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
