#!/usr/bin/env python3
"""Refresh heatmap from actual WMS bin outbound minus picking returns.

No credentials, raw work logs or customer/order details are written to the repo.
On an incomplete/invalid response the existing HTML is left untouched.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import sys

from scripts.jst_client import Client, SyncError, credentials, rows

ROOT = Path(__file__).resolve().parent
HTML = ROOT / "仓库热力图.html"
WORKLOG = "/open/webapi/wmsapi/worklog/getworklog"
STOCK = "/open/webapi/wmsapi/pack/pagequerypackanditems"
TZ = timezone(timedelta(hours=8))
PERIODS = (7, 15, 30, 60)
TYPES = ("BinPackToOut", "pick_return", "PickReturn")
NAMES = ("ALL_DATA", "SKU_DETAIL", "STYLES", "COOCCUR")


def data_span(html, name):
    match = re.search(r"(?:const|let|var)\s+" + name + r"\s*=\s*", html)
    if not match:
        raise SyncError(f"HTML 缺少 {name} 数据块")
    try:
        value, size = json.JSONDecoder().raw_decode(html[match.end():])
    except ValueError:
        raise SyncError(f"HTML 中 {name} 不是有效 JSON") from None
    if not isinstance(value, dict):
        raise SyncError(f"HTML 中 {name} 应为对象")
    return value, match.end(), match.end() + size


def extract_data(html):
    return {name: data_span(html, name)[0] for name in NAMES}


def replace_data(html, data):
    for name, value in data.items():
        _, start, end = data_span(html, name)
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        # Do not let names containing HTML close the script element.
        encoded = encoded.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        html = html[:start] + encoded + html[end:]
    return html


def extract_rows(payload, label):
    node = payload.get("data")
    if isinstance(node, list):
        return rows(node, label)
    if isinstance(node, dict) and isinstance(node.get("data"), list):
        return rows(node["data"], label)
    raise SyncError(label + " 响应数据列表缺失或结构异常")


def integer(value, label, signed=False):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.to_integral_value() or (number < 0 and not signed):
            raise InvalidOperation
        return int(number)
    except (InvalidOperation, TypeError, ValueError):
        raise SyncError(label + "必须是有效整数") from None


def parse_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed.astimezone(TZ)
    except (ValueError, TypeError, AttributeError):
        raise SyncError("工作日志 created 时间缺失或格式异常") from None


def required(row, field, label):
    value = row.get(field)
    if value is None or not str(value).strip():
        raise SyncError(f"{label}缺少 {field}")
    return str(value).strip()


def fetch_logs(client, now):
    """Use daily slices, 0-based pages, global autoid dedup, and fixed boundaries."""
    start = now - timedelta(days=60)
    found = {}
    fmt = lambda d: d.strftime("%Y-%m-%d %H:%M:%S")
    while start < now:
        end = min(start + timedelta(days=1), now)
        page = 0
        previous = None
        while True:
            biz = {"created_date_start": fmt(start), "created_date_end": fmt(end - timedelta(seconds=1)),
                   "page_num": page, "page_size": 50, "types": list(TYPES)}
            records = extract_rows(client.call(WORKLOG, biz), "WMS 工作日志")
            if len(records) > 50:
                raise SyncError("工作日志返回超过请求分页大小")
            fingerprint = tuple(required(v, "autoid", "工作日志") for v in records)
            if records and fingerprint == previous:
                raise SyncError("工作日志分页重复，拒绝发布不完整统计")
            previous = fingerprint
            for record in records:
                identity = required(record, "autoid", "工作日志")
                signature = tuple(record.get(k) for k in ("co_id", "type", "bin", "sku_id", "qty", "created"))
                if identity in found and found[identity][0] != signature:
                    raise SyncError("同一工作日志 autoid 出现冲突，拒绝重复计数")
                found[identity] = (signature, record)
            if len(records) < 50:
                break
            page += 1
            if page > 100000:
                raise SyncError("工作日志分页超过上限")
        start = end
    if not found:
        raise SyncError("60 天工作日志为空，首次同步拒绝清空历史页面")
    return [v[1] for v in found.values()]


def fetch_stock(client, wms_co_id=None):
    """Official cursor is inclusive: finish on empty or only the last cursor row."""
    cursor, found = 1, {}
    while True:
        biz = {"pack_type": "Bin", "pack_item_id_begin": cursor, "page_size": 500}
        if wms_co_id is not None:
            biz["wms_co_id"] = wms_co_id
        payload = client.call(STOCK, biz)
        records = extract_rows(payload, "箱及仓位库存")
        if not records:
            break
        ids = [integer(v.get("pack_item_id"), "库存 pack_item_id") for v in records]
        if min(ids) < cursor:
            raise SyncError("库存接口游标倒退")
        for ident, row in zip(ids, records):
            if ident in found and found[ident] != row:
                raise SyncError("拉取期间库存记录变动，请重试以取得一致库存")
            found[ident] = row
        if len(records) == 1 and ids[0] == cursor:
            break
        next_cursor = max(ids)
        if next_cursor <= cursor:
            raise SyncError("仓位库存游标没有前进")
        cursor = next_cursor
    if not found:
        raise SyncError("仓位库存为空，首次同步拒绝清空历史页面")
    return list(found.values())


class BinMap:
    """Normalize zero padding to existing layout; never silently drop a location."""
    def __init__(self, old_data):
        self.aliases = {}
        for period in old_data.values():
            for area, rs in period.items():
                for row, cs in rs.items():
                    for col, ls in cs.items():
                        for level in ls:
                            code = f"{area}-{row}-{col}-{level}"
                            self.aliases[self.identity(code)] = code

    @staticmethod
    def identity(value):
        match = re.fullmatch(r"([A-Za-z]+)-(\d+)-(\d+)-(\d+)", str(value).strip())
        if not match or any(int(v) <= 0 for v in match.groups()[1:]):
            raise SyncError("遇到无法映射到热力图的仓位编号，请核对仓位格式")
        return (match[1].upper(), *(int(v) for v in match.groups()[1:]))

    def __call__(self, value):
        identity = self.identity(value)
        if identity not in self.aliases:
            a, r, c, l = identity
            self.aliases[identity] = f"{a}-{r:02d}-{c:02d}-{l}"
        return self.aliases[identity]


def build(logs, stock, old, now, sku_info=None):
    bins = BinMap(old["ALL_DATA"])
    meta = {}
    for items in old["SKU_DETAIL"].values():
        for item in items:
            meta[str(item["s"])] = {"n": item.get("n", ""), "i": str(item.get("i") or "")}
    for sku, info in (sku_info or {}).items():
        if isinstance(info, list) and info:
            meta.setdefault(str(sku), {})["i"] = str(info[0])
    inventory = defaultdict(int)
    all_bins = set()
    warehouses = set()
    for row in stock:
        if row.get("pack_type") != "Bin":
            raise SyncError("库存接口未按 Bin 筛选，拒绝混入暂存位或箱库存")
        code = bins(required(row, "bin", "仓位库存"))
        sku = required(row, "sku_id", "仓位库存")
        inventory[code, sku] += integer(row.get("qty"), "库存数量", signed=True)
        if row.get("wms_co_id") is not None:
            warehouses.add(str(row["wms_co_id"]))
        all_bins.add(code)
    if len(warehouses) > 1:
        raise SyncError("当前页面未区分分仓，拒绝混合多个分仓的相同仓位")

    # Hold both gross movements and signed net values. Returns are dated by their own log time.
    counts = {f"{d}d": defaultdict(lambda: [0, 0]) for d in PERIODS}
    type_counts, signed_qty_counts = Counter(), Counter()
    for row in logs:
        kind = required(row, "type", "工作日志")
        if kind not in TYPES:
            raise SyncError("工作日志包含未请求的类型，请核对接口筛选")
        stamp = parse_time(row.get("created"))
        if not now - timedelta(days=60) <= stamp < now:
            raise SyncError("工作日志超出请求时间范围，拒绝不完整统计")
        code = bins(required(row, "bin", "工作日志"))
        sku = required(row, "sku_id", "工作日志")
        value = integer(row.get("qty"), "工作日志数量", signed=True)
        # Direction comes from operation type; both signed and unsigned qty representations count once.
        qty = abs(value)
        slot = 0 if kind == "BinPackToOut" else 1
        type_counts[kind] += 1
        signed_qty_counts["negative" if value < 0 else "nonnegative"] += 1
        all_bins.add(code)
        for days in PERIODS:
            if stamp >= now - timedelta(days=days):
                counts[f"{days}d"][code, sku][slot] += qty
    if not type_counts["BinPackToOut"]:
        raise SyncError("未收到仓位出库日志，拒绝用其他操作替代")

    keys = set(inventory) | set(counts["60d"])
    all_data = {f"{d}d": {} for d in PERIODS}
    detail = defaultdict(list)
    style_data = {}
    style_skus, style_bins = defaultdict(set), defaultdict(set)
    audit = {"updated_at": now.isoformat(), "timezone": "Asia/Shanghai", "window_end_exclusive": now.isoformat(),
             "formula": "abs(BinPackToOut.qty) - abs(pick_return/PickReturn.qty)",
             "worklog_types": dict(type_counts), "qty_signs": dict(signed_qty_counts),
             "warehouses": sorted(warehouses), "periods": {}}
    for period in all_data:
        gross_out = sum(v[0] for v in counts[period].values())
        gross_return = sum(v[1] for v in counts[period].values())
        audit["periods"][period] = {"outbound": gross_out, "returned": gross_return, "net": gross_out - gross_return,
                                    "negative_bin_sku_count": sum(v[0] < v[1] for v in counts[period].values())}
        for code in sorted(all_bins):
            area, row, col, level = code.split("-")
            all_data[period].setdefault(area, {}).setdefault(row, {}).setdefault(col, {})[level] = 0
    for code, sku in sorted(keys):
        item_meta = meta.get(sku, {})
        movement = {p: counts[p].get((code, sku), [0, 0]) for p in all_data}
        net = {p: v[0] - v[1] for p, v in movement.items()}
        detail[code].append({"s": sku, "q": net["30d"], "k": inventory.get((code, sku), 0),
                             "n": item_meta.get("n", ""), "i": item_meta.get("i", ""),
                             "periods": net, "outbound": {p: v[0] for p, v in movement.items()},
                             "returned": {p: v[1] for p, v in movement.items()}})
        area, row, col, level = code.split("-")
        for period, qty in net.items():
            all_data[period][area][row][col][level] += qty
        style = item_meta.get("i") or sku
        if style not in style_data:
            style_data[style] = {"name": item_meta.get("n") or old["STYLES"].get(style, {}).get("name", ""),
                                 "inv": 0, **{p: 0 for p in all_data}}
        style_data[style]["inv"] += inventory.get((code, sku), 0)
        for period, qty in net.items():
            style_data[style][period] += qty
        style_skus[style].add(sku)
        style_bins[style].add("-".join(code.split("-")[:3]))
    for style, data in style_data.items():
        data.update(skus=len(style_skus[style]), bins=sorted(style_bins[style]), bin_count=len(style_bins[style]))
        daily = data["30d"] / 30
        data["daily"] = round(daily, 1)
        data["days"] = max(0, int(data["inv"] / daily)) if daily > 0 else 999
    for period, info in audit["periods"].items():
        total = sum(v for a in all_data[period].values() for r in a.values() for c in r.values() for v in c.values())
        if total != info["net"] or sum(s[period] for s in style_data.values()) != total:
            raise SyncError("热力图、款式与工作日志汇总不一致")
    return {"ALL_DATA": all_data, "SKU_DETAIL": dict(detail), "STYLES": style_data}, audit


def render(original, data, audit):
    changed = replace_data(original, data)
    # Show the formula only when real data is successfully fetched. Existing order association is dated separately.
    marker = '<!-- JST_SYNC_STATUS -->'
    end_marker = '<!-- /JST_SYNC_STATUS -->'
    text = (f'数据更新：{audit["updated_at"]}（北京时间）；热度＝仓位出库－拣货归还。'
            '归还按发生时间扣减，跨期可为负；商品关联购买仍为历史数据。')
    status = marker + '<div style="padding:8px 20px;color:#666;font-size:12px">' + text + '</div>' + end_marker
    if marker in changed:
        start = changed.index(marker)
        end = changed.index(end_marker, start) + len(end_marker)
        changed = changed[:start] + status + changed[end:]
    else:
        changed = changed.replace('<body>', '<body>\n' + status, 1)
    extract_data(changed)
    return changed


def sync(client, path, now, dry_run=False):
    original = path.read_text(encoding="utf-8")
    old = extract_data(original)
    sku_path = ROOT / "sku_info_map.json"
    sku_info = json.loads(sku_path.read_text(encoding="utf-8")) if sku_path.exists() else {}
    logs = fetch_logs(client, now)
    stock = fetch_stock(client)
    data, audit = build(logs, stock, old, now, sku_info)
    changed = render(original, data, audit)
    if not dry_run:
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            temporary.write_text(changed, encoding="utf-8", newline="")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return audit


def sync_inventory(client, path, now, dry_run=False):
    from scripts.heatmap_stock import merge_inventory, render_inventory
    original = path.read_text(encoding="utf-8")
    old = extract_data(original)
    stock = fetch_stock(client, wms_co_id=10188262)
    stock_finished_at = datetime.now(TZ).replace(microsecond=0).isoformat()
    skus = sorted({str(row["sku_id"]) for row in stock
                   if row.get("qty") and str(row.get("bin", "")).split("-")[0] in set("ABCDEFGH")})
    metadata = {}
    for offset in range(0, len(skus), 100):
        batch = skus[offset:offset + 100]
        page = 1
        seen = set()
        while True:
            payload = client.call("/open/sku/query", {"sku_ids": ",".join(batch), "page_index": page, "page_size": 100})
            data = payload.get("data", {})
            records = rows(data.get("datas"), "商品资料")
            ids = {str(row["sku_id"]) for row in records}
            if ids - set(batch) or ids & seen or not isinstance(data.get("has_next"), bool):
                raise SyncError("商品资料筛选或分页异常")
            seen.update(ids)
            for row in records:
                metadata[str(row["sku_id"])] = {key: row.get(key) for key in ("i_id", "name", "category")}
            if not data["has_next"]:
                break
            page += 1
            if page > 1000 or not records:
                raise SyncError("商品资料分页未正常结束")
        # Missing product metadata does not invalidate actual bin stock.
        # Keep its quantity and flag the SKU for later metadata completion.
    changed_data, current, audit = merge_inventory(old, stock, metadata, stock_finished_at)
    changed = render_inventory(original, changed_data, current, audit, replace_data)
    extract_data(changed)
    if not dry_run:
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            temporary.write_text(changed, encoding="utf-8", newline="")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    return audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="本机凭据 JSON 路径；也可使用 JST_* 环境变量")
    parser.add_argument("--html", type=Path, default=HTML)
    parser.add_argument("--dry-run", action="store_true", help="取数和验证，不修改 HTML")
    parser.add_argument("--inventory-only", action="store_true", help="仅更新当前库存及商品资料，保留历史出库")
    args = parser.parse_args()
    try:
        runner = sync_inventory if args.inventory_only else sync
        audit = runner(Client(credentials(args.config)), args.html, datetime.now(TZ).replace(microsecond=0), args.dry_run)
        print(json.dumps({"status": "validated" if args.dry_run else "updated", **audit}, ensure_ascii=False, indent=2))
        return 0
    except SyncError as error:
        print(f"同步失败，旧 HTML 保持不变：{error}", file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError):
        print("同步失败，旧 HTML 保持不变：本地文件或 API 数据结构异常", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
