"""Refresh stock on the latest GitHub page and publish with optimistic SHA checking."""
import argparse
import base64
from datetime import datetime
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from scripts.jst_client import Client, SyncError, credentials
from update_heatmap import HTML, TZ, extract_data, sync_inventory

REPOSITORY = "xie1106/warehouse-schedule"
PAGE = "仓库热力图.html"


def github(token, path, body=None):
    req = Request("https://api.github.com/repos/" + REPOSITORY + path,
                  data=None if body is None else json.dumps(body).encode("utf-8"),
                  method="GET" if body is None else "PUT",
                  headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                           "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "warehouse-stock-sync"})
    attempts = 3 if body is None else 1
    for attempt in range(attempts):
        try:
            with urlopen(req, timeout=90) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code in (429, 502, 503, 504) and attempt + 1 < attempts:
                time.sleep(2 ** (attempt + 1))
                continue
            raise SyncError(f"GitHub HTTP {error.code}；请检查权限或并发更新") from None
        except (URLError, TimeoutError, ValueError, HTTPException, ConnectionError):
            if attempt + 1 < attempts:
                time.sleep(2 ** (attempt + 1))
                continue
            raise SyncError("GitHub 请求失败；请检查线上提交状态后重试") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--github-token-file", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        token = os.environ.get("GH_TOKEN") or (args.github_token_file.read_text(encoding="utf-8-sig").strip()
                                               if args.github_token_file else "")
        if not token:
            raise SyncError("缺少 GitHub token")
        endpoint = "/contents/" + quote(PAGE)
        remote = github(token, endpoint + "?ref=main")
        blob = remote if remote.get("encoding") == "base64" else github(token, "/git/blobs/" + remote["sha"])
        original = base64.b64decode(blob["content"])
        old = extract_data(original.decode("utf-8"))
        with tempfile.TemporaryDirectory(prefix="warehouse-stock-") as directory:
            page = Path(directory) / PAGE
            page.write_bytes(original)
            audit = sync_inventory(Client(credentials(args.config)), page, datetime.now(TZ))
            updated = page.read_bytes()
            data = extract_data(updated.decode("utf-8"))
            if any(data[key] != old[key] for key in ("ALL_DATA", "COOCCUR")):
                raise SyncError("库存更新意外修改历史出库或关联数据")
            if args.dry_run:
                print(json.dumps({"status": "validated", **audit}, ensure_ascii=False))
                return 0
            result = github(token, endpoint, {"message": "Refresh actual JST bin inventory",
                            "content": base64.b64encode(updated).decode("ascii"),
                            "sha": remote["sha"], "branch": "main"})
            temporary = HTML.with_suffix(".html.tmp")
            temporary.write_bytes(updated)
            temporary.replace(HTML)
            print(json.dumps({"status": "committed", "commit": result["commit"]["sha"],
                              "sha256": hashlib.sha256(updated).hexdigest(), **audit}, ensure_ascii=False))
        return 0
    except (SyncError, OSError, KeyError, ValueError, TypeError) as error:
        message = str(error) if isinstance(error, SyncError) else "本地配置或响应结构异常"
        print("库存发布失败：" + message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
