#!/usr/bin/env python3
"""从聚水潭拉取库位库存+出库数据，更新仓库热力图"""
import json, time, hashlib, requests, sys, os
from datetime import datetime, timedelta
from collections import defaultdict

# 聚水潭配置
JST_CONFIG = json.load(open(os.path.expanduser('~/.openclaw/workspace/scripts/jst_config.json')))
APP_KEY = JST_CONFIG['app_key']
APP_SECRET = JST_CONFIG['app_secret']
ACCESS_TOKEN = JST_CONFIG['access_token']
BASE_URL = 'https://openapi.jushuitan.com'

def jst_sign(params):
    s = APP_SECRET
    for k in sorted(params.keys()):
        s += k + str(params[k])
    s += APP_SECRET
    return hashlib.md5(s.encode()).hexdigest().upper()

def jst_post(api, biz):
    ts = int(time.time())
    params = {
        'app_key': APP_KEY,
        'access_token': ACCESS_TOKEN,
        'timestamp': ts,
        'version': '2',
        'charset': 'utf-8',
        'biz': json.dumps(biz, ensure_ascii=False),
    }
    params['sign'] = jst_sign(params)
    r = requests.post(BASE_URL + api, data=params, timeout=60)
    return r.json()

# ── 1. 拉取库位库存（inventory/bin/query）──
# PLACEHOLDER_PART2
def fetch_bin_inventory():
    """拉取所有库位库存"""
    print("[1/3] 拉取库位库存...")
    all_items = []
    page = 1
    while True:
        resp = jst_post('/open/inventory/bin/query', {
            'page_index': page,
            'page_size': 50,
        })
        if resp.get('code') != 0:
            print(f"  API错误: {resp}")
            break
        data = resp.get('data', {})
        items = data.get('datas', [])
        if not items:
            break
        all_items.extend(items)
        print(f"  第{page}页: {len(items)}条, 累计{len(all_items)}")
        if not data.get('has_next', False) and len(items) < 50:
            break
        page += 1
        time.sleep(0.3)
    print(f"  总计: {len(all_items)}条库位库存")
    return all_items
