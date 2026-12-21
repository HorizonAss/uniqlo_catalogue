# UNIQLO 四地区商品目录 · 版本 20261221T021601Z-1.0.0

- 采集时间（数据版本）：`2026-12-21T03:26:36Z`
- 发布时间：`2026-12-21T03:29:37Z`
- 程序 / 配置版本：`1.0.0` / `2026.05.19-1`
- 商品数：7,624
- 变体数：143,465
- 网页文件数 / 体积：3845 个 / 562.0 MB
- 官网商品页 / gh-pages 提交：`gh-pages` @ `a62945de29b806cec8b1d148869f76def97f32bf`

## 各市场

| 市场 | 名称 | 变体数 |
|---|---|---|
| UK | United Kingdom | 33,096 |
| AU | Australia | 21,379 |
| US | United States | 27,131 |
| CN | China Mainland | 61,859 |

## 校验

- `data/manifest.json` SHA256：`7e30f06820d584e11458f00196e5740423c3c9f95b1cc26c6b2ff917f7017820`
- `index.html` SHA256：`efcc4f72a434bb8eb69406b7ce2f365ae788ca8ccb9e257f636bd2ca5e0318a9`
- Excel：`downloads/uniqlo_current_all_markets.xlsx` / 40.8 MB / SHA256 `b6a553946644939dfb7452f0b58b2672fce0bcb488dc2c29b92546b922db0445`

## 页面改动

- `src/thumbnails.py`

## 其它源码改动

- `tools/deploy_web.py`
- `tools/publish.py`
- `tools/update_thumbnails.py`
- `tests/test_publish.py`
- `tests/test_thumbnails_headers.py`
- `tests/test_update_thumbnails.py`
- `README.md`

> 静态站点只保留最新一次（`gh-pages` 分支，孤立提交）；
> 每次发布的记录与当时的 manifest / summary 快照保存在本目录，历史保存在 `main`。
