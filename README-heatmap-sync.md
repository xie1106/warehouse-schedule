# 仓库热力图同步

2026-12-16 已使用现有聚水潭授权实测库存及商品接口，完成主仓 A–H 区真实库存更新。快照截止北京时间 11:37:22：391,023 件、2,429 个有库存仓位、13,134 个 SKU；18,996 条原始库存记录完整分页，商品资料全部匹配。

## 库存逻辑

- `/open/webapi/wmsapi/pack/pagequerypackanditems`：`pack_type=Bin`、`wms_co_id=10188262`，包含边界的 `pack_item_id_begin` 游标分页。合并同仓位同 SKU 的批次，校验重复 ID、数量及主仓 `wh_id=1`。
- `/open/sku/query`：每批100个 SKU，分页取得款号及品名。按用户要求，接口正常但查不到商品资料的 SKU 不再阻断更新；保留真实库存及已有资料，新 SKU 标为“资料待补”，缺失款号按 SKU 独立汇总。页面显示资料待补的 SKU 数及库存件数。接口错误、分页异常和库存校验失败仍停止发布。
- 全量替换 `SKU_DETAIL.k` 和 `STYLES.inv`，消失的旧库存清零。A–H 以外不计入当前热力图。
- 保留真实特殊仓位和子格，如 `A-1-1`、`E-02-08-1-1`。“查看当前库存”支持实际仓位、SKU、款号和品名搜索。

`ALL_DATA` 出库热度和 `COOCCUR` 关联购买仍为历史数据，截止时间未知。未把当前库存分摊为历史出库。新 SKU 无历史时显示“待同步”，不加入滞销建议。可销天数仍按历史出库估算，页面有说明。

## 运行

Python 3.10+，无第三方依赖。从仓库目录执行：

```text
python update_heatmap.py --inventory-only --config <仓库外的聚水潭凭据文件>
python -m scripts.refresh_inventory --config <仓库外的聚水潭凭据文件> --github-token-file <仓库外的GitHub令牌文件>
python -m unittest discover -s tests -v
```

第一条只更新本地 HTML；第二条先获取 GitHub main 最新 HTML，再取库存及商品资料，以远端原 SHA 发布。并发变更、接口或校验失败时保留线上页面。两者支持 `--dry-run`，完整取数校验而不发布。

聚水潭配置键为 `app_key`、`app_secret`、`access_token`，也支持环境变量 `JST_APP_KEY`、`JST_APP_SECRET`、`JST_ACCESS_TOKEN`。GitHub 令牌可用 `GH_TOKEN`。凭据、原始库存和工作日志禁止提交。令牌过期会停止报错，当前不自动续期。

## 每周更新

Codex 本地自动任务每周一北京时间10:00执行库存更新、发布并验证 Pages，本机需在线且 Codex 能执行任务。Pages 保持现有 main 分支部署。旧 Actions 草案未启用，不代表已配置云端定时任务。

## 出库待核对

`/open/webapi/wmsapi/worklog/getworklog` 已返回真实拣货归还记录，但最近24小时 `BinPackToOut` 未返回数据。不能据此清空原热度，需要核对租户实际出库操作类型、时间范围和归还关系。

继续按类型探测最近23小时，`PaperPickBinOut` 样本带实际仓位、数量为负，`pick_return` 带仓位、数量为正；`checkout` 样本无仓位。纸质批次样本包含“组装批次”，另有 `PaperPickToDefault` 的“下架任务”，因此不能将全部纸质批次直接当作销售出库，也不能重复叠加拣货和仓位扣减。此处只为第一页样本，不代表全量记录或完整业务口径。

默认完整同步模式是待实测的实现：按实际仓位和 SKU 汇总 `BinPackToOut` 减 `pick_return` / `PickReturn`，按日志时间统计7/15/30/60天。核对真实业务、数量方向、仓位格式及后台对账后才能发布。当前定时任务仅运行库存流程。
