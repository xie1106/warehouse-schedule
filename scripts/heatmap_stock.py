"""Refresh current stock independently of historical outbound observations."""
from collections import Counter, defaultdict
import json
import re

from scripts.jst_client import SyncError

VISIBLE_AREAS = set("ABCDEFGH")


def merge_inventory(old, stock, sku_metadata, updated_at):
    """Keep historical movements; replace every inventory count from a full snapshot."""
    if not stock:
        raise SyncError("仓位库存快照为空")
    aliases = {}

    def identity(code):
        parts = str(code).strip().split("-")
        return (parts[0].upper(), *(str(int(p)) if p.isdigit() else p for p in parts[1:]))

    for code in old["SKU_DETAIL"]:
        aliases[identity(code)] = code
    for areas in old["ALL_DATA"].values():
        for area, rows in areas.items():
            for row, cols in rows.items():
                for col, levels in cols.items():
                    for level in levels:
                        code = f"{area}-{row}-{col}-{level}"
                        aliases[identity(code)] = code
    detail = {}
    for code, items in old["SKU_DETAIL"].items():
        canonical = aliases.get(identity(code), code)
        by_sku = detail.setdefault(canonical, {})
        for item in items:
            sku = str(item["s"])
            if sku in by_sku:
                raise SyncError("历史仓位明细存在重复SKU，无法安全合并")
            by_sku[sku] = {**item, "k": 0}
    quantities = defaultdict(int)
    ignored = Counter()
    ids = set()
    for row in stock:
        if row.get("pack_type") != "Bin" or row.get("wh_id") != 1:
            raise SyncError("仅允许主仓区wh_id=1的真实仓位快照")
        if row.get("wms_co_id") not in (None, 0, 10188262):
            raise SyncError("快照混入其他分仓")
        ident = row.get("pack_item_id")
        if ident is None or ident in ids:
            raise SyncError("快照库存ID缺失或重复")
        ids.add(ident)
        raw = str(row.get("bin") or "").strip()
        area = raw.split("-")[0]
        qty = row.get("qty")
        if isinstance(qty, bool) or not isinstance(qty, (int, float)) or int(qty) != qty:
            raise SyncError("库存数量必须为整数")
        sku = str(row.get("sku_id") or "").strip()
        if not raw or not sku:
            raise SyncError("快照仓位或SKU缺失")
        if area not in VISIBLE_AREAS:
            ignored[area] += int(qty)
            continue
        code = aliases.get(identity(raw), raw)
        quantities[code, sku] += int(qty)
    for (code, sku), qty in quantities.items():
        if not qty:
            continue
        item = detail.setdefault(code, {}).setdefault(sku, {"s": sku, "q": None, "history_available": False})
        item["k"] = qty
        info = sku_metadata.get(sku, {})
        item["metadata_missing"] = sku not in sku_metadata
        item["i"] = str(info.get("i_id") or item.get("i") or sku)
        item["n"] = str(info.get("category") or item.get("n") or ("资料待补" if item["metadata_missing"] else ""))
        item["product_name"] = str(info.get("name") or item.get("product_name") or ("资料待补" if item["metadata_missing"] else ""))
    styles = {key: {**value, "inv": 0, "bins": [], "bin_count": 0} for key, value in old["STYLES"].items()}
    style_skus, style_bins = defaultdict(set), defaultdict(set)
    for code, items in detail.items():
        for sku, item in items.items():
            if not item["k"]:
                continue
            style = item.get("i") or sku
            if style not in styles:
                styles[style] = {"name": item.get("n", ""), "inv": 0, "skus": 0,
                                 "bins": [], "bin_count": 0, "daily": 0, "days": 999,
                                 "7d": 0, "15d": 0, "30d": 0, "60d": 0, "history_available": False}
            entry = styles[style]
            entry["inv"] += item["k"]
            entry["name"] = item.get("n") or entry.get("name", "")
            style_skus[style].add(sku)
            style_bins[style].add("-".join(code.split("-")[:3]) if len(code.split("-")) >= 4 else code)
    for style, entry in styles.items():
        entry["skus"] = len(style_skus[style])
        entry["bins"] = sorted(style_bins[style])
        entry["bin_count"] = len(style_bins[style])
        daily = entry.get("30d", 0) / 30
        entry["daily"] = round(daily, 1)
        entry["days"] = max(0, int(entry["inv"] / daily)) if daily > 0 else 999
    current = [{"bin": code, "s": sku, "k": qty,
                "i": detail[code][sku].get("i", sku), "n": detail[code][sku].get("n", ""),
                "name": detail[code][sku].get("product_name", ""),
                "metadata_missing": detail[code][sku].get("metadata_missing", False)}
               for (code, sku), qty in sorted(quantities.items()) if qty]
    total = sum(row["k"] for row in current)
    if total != sum(s["inv"] for s in styles.values()):
        raise SyncError("仓位库存与款式库存汇总不一致")
    meta = {"updated_at": updated_at, "wms_co_id": 10188262, "wh_id": 1,
            "zones": sorted(VISIBLE_AREAS), "qty": total,
            "bin_count": len({r["bin"] for r in current}), "sku_count": len({r["s"] for r in current}),
            "bin_sku_count": len(current), "source_rows": len(stock), "excluded_area_qty": dict(ignored),
            "outbound_updated": False, "outbound_as_of": None,
            "missing_metadata_sku_count": len({r["s"] for r in current if r["metadata_missing"]}),
            "missing_metadata_qty": sum(r["k"] for r in current if r["metadata_missing"]),
            "special_bin_count": len({r["bin"] for r in current if not re.fullmatch(r"[A-Z]+-\d+-\d+-\d+", r["bin"])})}
    return {"SKU_DETAIL": {code: list(items.values()) for code, items in detail.items()}, "STYLES": styles}, current, meta


STOCK_UI = r'''
// JST_CURRENT_STOCK_UI
function showCurrentStock(){
  modalTitle.textContent='当前仓位库存';
  modal.classList.add('show');
  modalBody.innerHTML='<div style="padding:12px"><div style="margin-bottom:8px">主仓 A–H 区 · '+INVENTORY_META.updated_at.slice(0,19).replace('T',' ')+'（北京时间）<br>库存 '+INVENTORY_META.qty.toLocaleString()+' 件 / '+INVENTORY_META.bin_count+' 个仓位 / '+INVENTORY_META.sku_count+' 个SKU</div><input id="stockSearch" placeholder="搜索仓位、SKU、款号或品名" style="width:100%;box-sizing:border-box;padding:10px"><div id="stockResults" style="overflow:auto;margin-top:8px"></div></div>';
  const input=document.getElementById('stockSearch');
  input.oninput=()=>renderCurrentStock(input.value);
  renderCurrentStock('');
}
function stockEscape(s){return String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function renderCurrentStock(query){
  const q=query.trim().toLowerCase();
  const found=CURRENT_STOCK.filter(r=>!q||[r.bin,r.s,r.i,r.n,r.name].some(v=>String(v||'').toLowerCase().includes(q)));
  let h='<div style="padding:6px 0">匹配 '+found.length+' 条，库存 '+found.reduce((s,r)=>s+r.k,0).toLocaleString()+' 件'+(found.length>500?'（仅展示前500条，请搜索缩小范围）':'')+'</div><table class="dt"><thead><tr><th>实际仓位</th><th>SKU</th><th>款号</th><th>品名</th><th>库存</th></tr></thead><tbody>';
  for(const r of found.slice(0,500))h+='<tr><td>'+stockEscape(r.bin)+'</td><td>'+stockEscape(r.s)+'</td><td>'+stockEscape(r.i)+'</td><td>'+stockEscape(r.name||r.n)+'</td><td>'+r.k.toLocaleString()+'</td></tr>';
  document.getElementById('stockResults').innerHTML=h+'</tbody></table>';
}
// /JST_CURRENT_STOCK_UI
'''


def render_inventory(original, changed_data, current, meta, replace_data):
    changed = replace_data(original, changed_data)
    marker, end = '<!-- JST_INVENTORY_STATUS -->', '<!-- /JST_INVENTORY_STATUS -->'
    missing_note = (f'<br>商品资料待补：{meta["missing_metadata_sku_count"]} 个SKU、{meta["missing_metadata_qty"]:,} 件；真实库存已计入，缺失款号暂按SKU单独汇总。'
                    if meta.get("missing_metadata_sku_count") else '')
    banner = (marker + '<div style="padding:8px 20px;background:#e8f5e9;color:#245c32;font-size:13px">'
              f'库存更新：{meta["updated_at"][:19].replace("T", " ")}（北京时间）｜主仓 A–H 区：{meta["qty"]:,} 件。'
              '<button onclick="showCurrentStock()" style="margin:0 8px;padding:5px 10px;cursor:pointer">查看当前库存</button>'
              '<br>出库热度、关联购买仍为历史数据，截止时间待核实；可销天数暂按历史出库估算。特殊仓位及子格在“当前库存”中按实际编号查询。'
              + missing_note + '</div>' + end)
    if marker in changed:
        start = changed.index(marker)
        finish = changed.index(end, start) + len(end)
        changed = changed[:start] + banner + changed[finish:]
    else:
        changed = changed.replace('<body>', '<body>\n' + banner, 1)
    block_start, block_end = '// JST_CURRENT_STOCK_DATA', '// /JST_CURRENT_STOCK_DATA'
    encode = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace('<', '\\u003c').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029')
    block = block_start + '\nconst CURRENT_STOCK=' + encode(current) + ';\nconst INVENTORY_META=' + encode(meta) + ';\n' + block_end
    if block_start in changed:
        start = changed.index(block_start)
        finish = changed.index(block_end, start) + len(block_end)
        changed = changed[:start] + block + changed[finish:]
    else:
        pos = changed.rfind('</script>')
        changed = changed[:pos] + '\n' + block + '\n' + STOCK_UI + '\n' + changed[pos:]
    changed = changed.replace("styleList.filter(s=>s['30d']<20", "styleList.filter(s=>s.history_available!==false && s['30d']<20")
    changed = changed.replace("withInv.filter(s=>s.days>90", "withInv.filter(s=>s.history_available!==false && s.days>90")
    changed = changed.replace("it.q.toLocaleString()", "(it.q==null?'待同步':it.q.toLocaleString())")
    changed = changed.replace("+(it.k||0)+','+it.q+'\\n'", "+(it.k||0)+','+(it.q==null?'待同步':it.q)+'\\n'")
    return changed
