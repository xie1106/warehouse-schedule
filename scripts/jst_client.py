"""Minimal JST read-only client. Never print credentials or raw API errors."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class SyncError(RuntimeError):
    pass


def sign(secret, params):
    ordered = "".join(str(k) + str(params[k]) for k in sorted(params)
                      if k.lower() != "sign" and params[k] not in (None, ""))
    return hashlib.md5((secret + ordered).encode("utf-8")).hexdigest()


def credentials(config=None):
    path = config or os.environ.get("JST_CONFIG_FILE")
    local = {}
    if path:
        try:
            local = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise SyncError("无法读取本机聚水潭配置文件") from None
        if not isinstance(local, dict):
            raise SyncError("聚水潭配置必须为 JSON 对象")
    auth = {key: os.environ.get("JST_" + key.upper()) or local.get(key)
            for key in ("app_key", "app_secret", "access_token")}
    if any(not isinstance(v, str) or not v.strip() for v in auth.values()):
        raise SyncError("缺少 JST_APP_KEY / JST_APP_SECRET / JST_ACCESS_TOKEN；请配置 Secrets 或本机文件，不要在聊天中发送密钥")
    return auth


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, auth, interval=0.7):
        self.auth, self.interval, self.last_request = auth, interval, 0
        self.opener = build_opener(NoRedirect)

    def call(self, path, biz):
        allowed = {"/open/webapi/wmsapi/worklog/getworklog",
                   "/open/webapi/wmsapi/pack/pagequerypackanditems",
                   "/open/sku/query",
                   "/open/orders/out/simple/query"}
        if path not in allowed:
            raise SyncError("只允许调用已核对的只读接口")
        for attempt in range(3):
            time.sleep(max(0, self.last_request + self.interval - time.monotonic()))
            params = {"app_key": self.auth["app_key"], "access_token": self.auth["access_token"],
                      "timestamp": str(int(time.time())), "version": "2", "charset": "utf-8",
                      "biz": json.dumps(biz, ensure_ascii=False, separators=(",", ":"))}
            params["sign"] = sign(self.auth["app_secret"], params)
            req = Request("https://openapi.jushuitan.com" + path, data=urlencode(params).encode("utf-8"),
                          headers={"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
            self.last_request = time.monotonic()
            try:
                with self.opener.open(req, timeout=45) as response:
                    payload = json.load(response)
            except HTTPError as e:
                if e.code in (429, 502, 503, 504) and attempt < 2:
                    time.sleep(2 ** (attempt + 1)); continue
                raise SyncError(f"接口 {path} HTTP {e.code}") from None
            except (URLError, TimeoutError, ConnectionError):
                if attempt < 2:
                    time.sleep(2 ** (attempt + 1)); continue
                raise SyncError(f"接口 {path} 网络连接失败") from None
            except (ValueError, TypeError):
                raise SyncError(f"接口 {path} 返回了无效 JSON") from None
            if not isinstance(payload, dict):
                raise SyncError(f"接口 {path} 响应结构异常")
            code = payload.get("code")
            if code in (200, "200") and attempt < 2:
                time.sleep(13)
                continue
            if type(code) not in (int, str) or code not in (0, "0"):
                safe = str(code) if type(code) == int or (isinstance(code, str) and code.lstrip("-").isdigit()) else "unknown"
                message = str(payload.get("msg") or payload.get("message") or "")
                if safe == "110" and "白名单" in message:
                    addresses = []
                    for candidate in re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", message):
                        try:
                            addresses.append(str(ipaddress.IPv4Address(candidate)))
                        except ipaddress.AddressValueError:
                            continue
                    if addresses:
                        raise SyncError(f"接口 {path} 返回错误码 110；聚水潭识别的出口 IP {', '.join(dict.fromkeys(addresses))} 不在应用 IP 白名单中")
                raise SyncError(f"接口 {path} 返回错误码 {safe}；请检查权限、令牌及请求参数")
            return payload


def rows(value, label):
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise SyncError(label + " 数据列表缺失或结构异常")
    return value
