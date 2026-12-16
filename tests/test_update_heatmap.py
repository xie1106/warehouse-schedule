import unittest
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone

import update_heatmap as heatmap
from scripts.jst_client import SyncError


TZ = timezone(timedelta(hours=8))


def log(autoid, kind, qty, days=1, bin_code="C-07-3-1", sku="SKU-1"):
    return {"autoid": str(autoid), "type": kind, "qty": str(qty), "bin": bin_code,
            "sku_id": sku, "created": (NOW - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")}


NOW = datetime(2026, 12, 10, 12, 0, tzinfo=TZ)
OLD = {"ALL_DATA": {f"{d}d": {"C": {"07": {"03": {"1": 0}}}} for d in (7, 15, 30, 60)},
       "SKU_DETAIL": {}, "STYLES": {}, "COOCCUR": {}}
STOCK = [{"pack_item_id": 1, "pack_type": "Bin", "bin": "C-7-3-1", "sku_id": "SKU-1", "qty": 9, "wms_co_id": 11}]


class HeatmapTests(unittest.TestCase):
    def test_outbound_minus_return_and_ranges(self):
        logs = [log(1, "BinPackToOut", 10, 2), log(2, "pick_return", 3, 2),
                log(3, "PickReturn", 1, 10), log(4, "BinPackToOut", 2, 40)]
        result, audit = heatmap.build(logs, STOCK, OLD, NOW, {"SKU-1": ["STYLE-1", "Navy", "M"]})
        self.assertEqual([result["ALL_DATA"][p]["C"]["07"]["03"]["1"] for p in ("7d", "15d", "30d", "60d")], [7, 6, 6, 8])
        item = result["SKU_DETAIL"]["C-07-03-1"][0]
        self.assertEqual(item["outbound"]["30d"], 10)
        self.assertEqual(item["returned"]["30d"], 4)
        self.assertEqual(item["q"], 6)
        self.assertEqual(item["k"], 9)
        self.assertEqual(result["STYLES"]["STYLE-1"]["30d"], 6)
        self.assertEqual(audit["periods"]["30d"]["net"], 6)

    def test_return_can_make_period_net_negative_and_is_visible(self):
        result, audit = heatmap.build([log(1, "pick_return", 4), log(2, "BinPackToOut", 2, 50)], STOCK, OLD, NOW)
        self.assertEqual(result["ALL_DATA"]["7d"]["C"]["07"]["03"]["1"], -4)
        self.assertEqual(audit["periods"]["7d"]["negative_bin_sku_count"], 1)

    def test_rejects_unmapped_bin(self):
        with self.assertRaises(SyncError):
            heatmap.build([log(1, "BinPackToOut", 1, bin_code="TEMP-01")], STOCK, OLD, NOW)

    def test_rejects_mixed_warehouses(self):
        stock = STOCK + [{**STOCK[0], "pack_item_id": 2, "wms_co_id": 12}]
        with self.assertRaises(SyncError):
            heatmap.build([log(1, "BinPackToOut", 1)], stock, OLD, NOW)

    def test_rejects_other_outbound_types_to_prevent_double_counting(self):
        with self.assertRaises(SyncError):
            heatmap.build([log(1, "PaperPickBinOut", 50)], STOCK, OLD, NOW)

    def test_inclusive_stock_cursor_and_batch_aggregation(self):
        class FakeClient:
            def __init__(self):
                self.calls = []
            def call(self, path, biz):
                self.calls.append(biz)
                response = [{**STOCK[0], "pack_item_id": 2}, {**STOCK[0], "pack_item_id": 3}]
                return {"data": {"data": response if len(self.calls) == 1 else response[-1:]}}
        client = FakeClient()
        stock = heatmap.fetch_stock(client)
        self.assertEqual([v["pack_item_id"] for v in stock], [2, 3])
        self.assertEqual([c["pack_item_id_begin"] for c in client.calls], [1, 3])
        result, _ = heatmap.build([log(1, "BinPackToOut", -5)], stock, OLD, NOW)
        self.assertEqual(result["SKU_DETAIL"]["C-07-03-1"][0]["k"], 18)
        self.assertEqual(result["SKU_DETAIL"]["C-07-03-1"][0]["q"], 5)

    def test_worklog_pagination_deduplicates_and_fixes_time_boundary(self):
        class FakeClient:
            def __init__(self):
                self.calls = []
            def call(self, path, biz):
                self.calls.append(biz)
                if len(self.calls) == 1:
                    result = [log(n, "BinPackToOut", 1, 60) for n in range(50)]
                elif len(self.calls) == 2:
                    result = [log(49, "BinPackToOut", 1, 60)]
                else:
                    result = []
                return {"data": result}
        client = FakeClient()
        records = heatmap.fetch_logs(client, NOW)
        self.assertEqual(len(records), 50)
        self.assertEqual(client.calls[0]["page_num"], 0)
        self.assertEqual(client.calls[1]["page_num"], 1)
        self.assertEqual(client.calls[0]["created_date_end"], '2026-10-12 11:59:59')

    def test_failed_fetch_preserves_html_bytes(self):
        class FailingClient:
            def call(self, path, biz):
                raise SyncError("permission denied")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'heatmap.html'
            original = b'const ALL_DATA={}; const SKU_DETAIL={}; const STYLES={}; const COOCCUR={};'
            target.write_bytes(original)
            with self.assertRaises(SyncError):
                heatmap.sync(FailingClient(), target, NOW)
            self.assertEqual(target.read_bytes(), original)

    def test_html_data_replacement_keeps_javascript_parseable(self):
        html = "const ALL_DATA = {};\nlet SKU_DETAIL={}; const STYLES={}; const COOCCUR={};"
        replaced = heatmap.replace_data(html, {"ALL_DATA": {"a": "<b>"}})
        self.assertIn('"\\u003cb>"', replaced)
        self.assertEqual(heatmap.extract_data(replaced)["ALL_DATA"]["a"], "<b>")


if __name__ == "__main__":
    unittest.main()
