# UNIQLO 四地区商品目录 · 版本 20261221T160200Z-1.0.0

- 采集时间（数据版本）：`2026-12-21T16:09:12Z`
- 发布时间：`2026-12-21T16:15:59Z`
- 程序 / 配置版本：`1.0.0` / `2026.05.19-1`
- 商品数：7,624
- 变体数：143,465
- 网页文件数 / 体积：3845 个 / 562.5 MB
- 官网商品页 / gh-pages 提交：`gh-pages` @ `c5ebad0aee2ecba85e7f4b7fba76263f2e788627`

## 各市场

| 市场 | 名称 | 变体数 |
|---|---|---|
| UK | United Kingdom | 33,096 |
| AU | Australia | 21,379 |
| US | United States | 27,131 |
| CN | China Mainland | 61,859 |

## 校验

- `data/manifest.json` SHA256：`ca37fe319976738009adc9dc8f88156bbb5c6358281025cba29e2c5fa9a8a086`
- `index.html` SHA256：`2844c621e5552279731d2f338d9abde921d8a0001d2b6d1a32b3bc1fd32ab51d`
- Excel：`downloads/uniqlo_current_all_markets.xlsx` / 41.2 MB / SHA256 `1a426a2a6e912f5a4f3ed486c05555dd4ae342faff3b3e1e4896565e63323a4e`

## 页面改动

- `src/thumbnails.py`
- `src/web_assets/app.js`
- `src/web_assets/index.html`
- `src/web_assets/styles.css`
- `src/web_catalog.py`

## 其它源码改动

- `tools/check_frontend_contract.py`
- `tools/deploy_web.py`
- `tools/publish.py`
- `tools/update_thumbnails.py`
- `tools/verify_catalogue_ui.py`
- `tools/verify_delisting.py`
- `tools/verify_portable.py`
- `tools/verify_taxonomy.py`
- `tests/fixtures/au_product_l2s.json`
- `tests/fixtures/cn_classification.json`
- `tests/fixtures/cn_prodinfo.json`
- `tests/fixtures/cn_product_shell.html`
- `tests/fixtures/cn_search_page.json`
- `tests/fixtures/cn_spu.json`
- `tests/fixtures/cn_stock.json`
- `tests/fixtures/uk_catalog_page.json`
- `tests/fixtures/uk_product_l2s.json`
- `tests/fixtures/uniqlo_cn_robots.txt`
- `tests/fixtures/uniqlo_com_robots.txt`
- `tests/fixtures/us_product_l2s.json`
- `tests/test_cn_adapter.py`
- `tests/test_market_normalization.py`
- `tests/test_publish.py`
- `tests/test_robots_and_web.py`
- `tests/test_update_mode.py`
- `README.md`
- `docs/DEVELOPER_GUIDE.md`
- `.gitignore`
- `audit/variants.jsonl`

> 静态站点只保留最新一次（`gh-pages` 分支，孤立提交）；
> 每次发布的记录与当时的 manifest / summary 快照保存在本目录，历史保存在 `main`。
