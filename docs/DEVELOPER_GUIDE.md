# 开发文档 · UNIQLO 四地区商品目录采集工程

> 这是面向维护者 / 开发者的详细文档（原仓库 README），包含采集器设计、接口、字段、构建与部署的全部细节。
> 面向普通用户的介绍请看仓库根目录的 [README.md](../README.md)。

---

# UNIQLO 四地区商品目录采集工程（UK / AU / US / CN）

按 `UNIQLO_Crawler_README_v2_Web_Excel.md` 实现的可运行工程：采集优衣库英国、澳大利亚、美国、
中国大陆四个市场**官网公开在售商品**，标准化“市场 × 商品 × 颜色 × 尺码”变体，输出
SQLite 规范化库、Excel 工作簿与一个 manifest 驱动、HTML/CSS/JS/JSON 完全分离的静态网页档案目录。

- 站点侦察证据：`docs/site_notes.md`（每个接口、字段、状态码都有实测记录）
- 一致性保证：Excel 与网页**都从同一份 SQLite 规范化库生成**，构建时校验
  `分区记录数 = 数据库变体数 = Excel 明细行数 = manifest 声明数`，不一致即失败。

---

## 1. 结论先行：本次交付覆盖到什么程度

本次交付的 `output/` 是**四个市场的完整公开目录**（详情阶段未设上限）。

| 市场 | 状态 | 目录发现数 | 已解析商品 | 变体记录 | 价格覆盖 | 数据来源 |
|---|---|---|---|---|---|---|
| UK | ✅ ok | 1389（接口报告 1447） | 1389 | 25,424 | 100% | 公开 catalog + l2s JSON API |
| AU | ✅ ok | 1278 | 1278 | 17,687 | 100% | 同上（AUD；儿童 `Age3-4(110)` 原样保留） |
| US | ✅ ok | 1269 | 1269 | 20,877 | 100% | 同上（USD） |
| CN | ⚠️ ok（robots 覆盖） | 1816（75 个分类） | 1816 | 44,942 | 100% | uniqlo.cn 公开 JSON（spu / stock / search） |

合计 **108,930 条变体记录 / 5,752 个商品款式**，`parse_status` 全为 `ok`；库存状态分布
`in_stock 58,375 / low_stock 14,810 / out_of_stock 26,327 / not_listed 271 / unknown 9,147`，
其中 26,336 条有促销价、21,073 条当前价低于原价。

产物体积随之变大：Excel 27 MB、`web/` 约 380 MB、便携包 zip 28.6 MB、SQLite 237 MB。
想要轻量版（每市场 500 个商品、zip 约 8 MB）用：

```bash
python -m src.main --markets UK,AU,US,CN --output-dir output_full \
    --max-products 500 --build-web --portable-bundle
```

注意 `--max-products` 是**调试用抽样**：它只会解析前 N 个商品，且不参与下架判定
（报告里会写 `delisting reconciliation skipped`），正式/周更请勿使用。

### 中国站：为什么现在能抓到，以及代价

`www.uniqlo.cn/robots.txt` 对 `User-Agent: *` 声明 `Disallow: /`。按 README 的默认要求，
程序本来会停在 `blocked_by_policy`；本次按**你的明确指示**打开了覆盖开关：

```yaml
CN:
  respect_robots: false    # config/markets.yaml
```

- 覆盖不是静默的：每次运行都会打 WARNING，`crawl_report.json` 里
  `policy_overrides.robots_waived_origins` 会列出被覆盖的域名，报告里还带着 robots.txt 的原文结论。
- 覆盖不等于绕过：不登录、不处理验证码、不碰账户/购物车/支付接口，只读公开 JSON。
- **风险自负**：这批 CN 数据是在违反站点声明的抓取策略下取得的，再分发前请自行评估站点条款。
- 技术上也不是"硬闯"：CN 首页/详情页对普通 HTTP 客户端只返回 6 KB 的 SPA 外壳，真正的数据在
  `data/products/spu/zh_CN/{code}.json`、`data/shop_classification_PC.json`、
  `d.uniqlo.cn/p/stock/stock/query/zh_CN` 等公开接口里（无登录、无令牌），
  定位过程与请求体见 `docs/site_notes.md` §5。

想恢复合规默认行为：把 `respect_robots` 改回 `true`（或删掉该行），CN 会重新变成
`blocked_by_policy`，其它三个市场不受影响。

**不要把本目录理解为“四地区全部在售商品的完整清单”。** 每个市场的发现数、解析数、覆盖率与未解决
问题都写在 `output/crawl_report.json` 的 `markets.*` 与 `acceptance_notes` 里。

### 全量运行

```bash
python -m src.main --markets UK,AU,US,CN --output-dir output --build-web
```

预期：UK/AU/US 约 3,900 个商品 + CN 约 1,800 个商品，合计约 5,700 个商品、约 11 万条变体、
Excel 约 27 MB、`web/data` 约 380 MB；按 4 请求/秒的礼貌速率约需 60–90 分钟
（失败可 `--resume` 续跑）。本次交付的 `output/` 就是这一档。

---

## 2. 安装

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
```

Python 3.11+（实测 3.12）。`playwright` 为可选项，默认流程完全不使用浏览器。

## 3. 运行

```bash
# 正式运行：四个市场，完整分页，生成 Excel + 网页
python -m src.main --markets UK,AU,US,CN --output-dir output --build-web

# 调试：每个市场最多 50 个商品，每个分类最多 2 页
python -m src.main --markets UK,AU --max-products 50 --max-category-pages 2

# 只产出数据与 Excel，不建网页
python -m src.main --markets UK --no-web

# 断点续跑（跳过已入库商品）+ 带日期快照
python -m src.main --markets UK,AU,US --resume --snapshot

# 定时更新（每周一次）：记录变动、标记下架、重建全部产物
python -m src.main --markets UK,AU,US,CN --output-dir output --build-web --portable-bundle --update
```

### 3.1 命令行选项

| 选项 | 说明 |
|---|---|
| `--markets UK,AU,US,CN` | 选择市场，默认四个全选 |
| `--output-dir PATH` | 输出目录（Excel / SQLite / report / web 都在里面），默认 `output` |
| `--output PATH` | 单独指定 xlsx 路径 |
| `--build-web` / `--no-web` | 是否生成网页（默认生成） |
| `--portable-bundle` | 额外生成 `output/uniqlo_web_portable/` 与 `.zip`：`file://` 双击可用的便携版 |
| `--update` | 增量更新：写 `runs` / `variant_history`，并对**完整采集**的市场把未出现的变体标记为 `not_listed` |
| `--web-only` | 不抓取，只从现有数据库重建 Excel / 网页 / 便携包（改完生成逻辑后修现网页面用） |
| `--max-category-pages N` | 调试：每个分类最多 N 页（正式运行不设上限） |
| `--max-products N` | 调试：每个市场最多 N 个商品进入详情阶段 |
| `--refresh-cache` | 忽略缓存重新请求 |
| `--resume` | 从已完成任务续跑（跳过已入库商品） |
| `--no-browser` | 禁用（可选的）Playwright 回退，仅诊断用 |
| `--snapshot` | 额外保存一次带日期的历史快照到 `output/snapshots/` |
| `--log-level INFO` | 日志级别 |
| `--min-interval SEC` | 覆盖同域请求间隔（默认 0.25 s） |
| `--page-size N` | 覆盖目录分页大小（上限 100） |
| `--category-depth N` | 分类树遍历深度，1–4，默认 2（`部门 > 大类`）；每加一层请求数成倍增加 |

退出码：`0` 全部成功，`1` 有市场失败或一致性校验失败，`3` 部分成功（存在部分解析/被策略阻断的市场）。

## 4. 输出结构

```text
output/
├── uniqlo_current_all_markets.xlsx      # 主交付：变体明细 / 商品汇总 / 采集日志
├── uniqlo_current_all_markets.sqlite    # 规范化唯一事实来源（可续跑、可审计）
├── crawl_report.json                    # 采集与数据质量报告（含一致性校验）
├── crawl.log                            # 运行日志（不含任何凭证）
├── audit/variants.jsonl                 # 追加式审计流水（每个变体一行）
├── snapshots/                           # --snapshot 时生成
└── web/
    ├── index.html                       # 仅页面骨架，不含任何商品记录
    ├── assets/styles.css                # 独立样式
    ├── assets/app.js                    # 独立检索/筛选/按需加载逻辑
    ├── data/manifest.json               # 数据入口：版本、分区路径、记录数、sha256
    ├── data/summary.json                # 总览聚合 + 完整性警告
    ├── data/taxonomy.json               # 分类树（由采集到的分类节点生成）
    ├── data/search-index/UK.json        # 轻量检索索引，按市场拆分
    ├── data/records/UK/…                # 完整变体记录，按 市场 × 部门 分区
    └── downloads/uniqlo_current_all_markets.xlsx
```

### 4.1 Excel 三张表

* **变体明细**：一行一个“市场/商品/颜色/尺码”变体，50 列（38 个规范列 + 12 个扩展列）。
  所有代码、URL、自建键按**文本**单元格写入，`09`/`003`/`130` 的前导零不会丢失；
  价格是**数值**并且旁边保留 `currency_code` 与 `price_text`；缺失价格为**空**而不是 `0`；
  首行冻结、带 Excel Table 与自动筛选、按 市场 → 商品名 → 颜色 → 尺码 排序。
* **商品汇总**：一行一个市场内商品款式，含颜色数、尺码数、变体数、当前价区间（仅同市场同币种）、
  可购/缺货/未知库存变体数、首次发现与最近采集时间。
* **采集日志**：分类、目录分页、商品页、市场汇总各自成行，含 `run_id`、目标 URL、HTTP 状态、
  发现/成功/部分/失败数、变体数、失败类型与错误摘要、侦察状态、覆盖率说明、程序与配置版本。

### 4.2 关键字段口径

| 字段 | 口径 |
|---|---|
| `variant_key` | 项目自建稳定键 `{market}|{product_url_key}|{color}|{size}`（CN 用 `productCode`）。**不是官方 SKU**；含 `|` 的原始值会转义 |
| `official_sku` | 官网公开接口明确给出的变体级编码：UK/AU/US 用 `l2Id`，CN 用 `omsSkuCode`（如 `48751731002000`），否则为空 |
| `official_l2_id` | 变体级标识：UK/AU/US 为 `l2Id`，CN 为 `skuId`（如 `386361`） |
| `cn_variant_code` | **CN 专属**：自动取 `official_l2_id`（缺失时取 `official_sku`），让 CN 每行都有可检索的变体级代码；其他市场为空 |
| `product_url_key` | 详情页路径代码 `E487518-000`，与展示 `Product ID` 分开存储；CN 为空（用 `cn_product_code`） |
| `price_current` | 当前售价：有 `promo` 用 `promo.value`，否则 `base.value` |
| `price_original` / `price_sale` | `base.value` / `promo.value`（无促销时为空） |
| `lowest_price_30d` | 仅当数据源明确提供才填；该接口没有此字段，因此恒为空 |
| `is_listed` | 是否出现在当前公开目录结果中 |
| `stock_status` | `in_stock` / `out_of_stock` / `low_stock` / `preorder` / `not_listed` / `unknown`，来自 `stocks[l2Id].statusCode` |
| `is_purchasable` | 有明确证据才填 `true/false`，否则留空 |
| `source_method` | `api_json`（本工程实际使用）/ `embedded_json` / `html` / `playwright_dom` |
| `parse_status` | `ok` / `partial` / `needs_review` / `failed` |

不同币种（GBP/AUD/USD/CNY）不会相加，也不会被当作可比价格；价格比较只在单一市场内进行。

### 4.3 已知字段限制

* `material` / `product_description` / `image_urls` 三列：UK/AU/US 为空（材质与长描述只存在于
  商品详情页内嵌的 SSR 状态，每商品约 1 MB HTML，默认流程为礼貌抓取没有逐页下载）；CN 有值
  （`spu.summary.material`、`spu.desc.instruction`）。
* `lowest_price_30d` 恒为空：接口不提供该字段（见 `docs/site_notes.md` §3.5）。
* `official_sku` 取自接口的变体级编码；商品没有变体矩阵时为空，此时仅靠 `variant_key` 检索。
* CN 的 `variant_url` 为空：CN 详情页没有可验证的颜色/尺码预选参数，按 README 要求不臆造。
* CN 的会员价/优惠券叠加没有采集，`discount_percent` 只反映 `varyPrice` 与 `originPrice` 的差额。

## 5. 定时更新（例如每周一）

### 5.1 一条命令

```bash
python -m src.main --markets UK,AU,US,CN --output-dir output \
    --build-web --portable-bundle --update
```

`--update` 与普通运行的区别：

| | 普通运行（默认） | `--update` |
|---|---|---|
| 变体写入 | 按 `variant_key` upsert | 同上 |
| 本次没出现的变体 | 保持原样 | **标记 `not_listed`**（行保留，不删除） |
| 价格/库存变动 | 不记录 | 写入 `variant_history`（只在真的变化时写） |
| 运行台账 | 无 | 写入 `runs` 表（new/updated/delisted/history） |
| 安全阀 | — | 只有**完整采集且无解析失败**的市场才做下架判定；`--max-products` 截断过的市场自动跳过 |

查看历史与变动：

```bash
python tools/show_changes.py output          # 最近运行 + 本次变动分类 + 库存分布
python tools/show_changes.py output 10 --history   # 附带最近 20 条价格/库存变化
```

### 5.2 Windows：任务计划程序（每周一 03:00）

```powershell
# 1) 注册任务（当前用户即可，不需要管理员）
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\register_task.ps1

# 2) 立刻验证一次，不用等到周一
Start-ScheduledTask -TaskName "UNIQLO Weekly Catalogue Update"

# 3) 查看结果
Get-ScheduledTask -TaskName "UNIQLO Weekly Catalogue Update" | Get-ScheduledTaskInfo
Get-Content output\logs\update_*.log -Tail 30
```

也可以直接用 `schtasks`（等价）：

```cmd
schtasks /Create /SC WEEKLY /D MON /TN "UNIQLO Weekly Catalogue Update" ^
  /TR "powershell -NoProfile -ExecutionPolicy Bypass -File \"%CD%\scripts\run_weekly.ps1\"" ^
  /ST 03:00 /F
```

不想用 PowerShell 就双击 `scripts\update_weekly.bat`（同样跑完整流程并写日志）。

### 5.3 macOS / Linux：cron

```bash
chmod +x scripts/update_weekly.sh
crontab -e
# 每周一 03:00
0 3 * * 1 cd /path/to/get_uniqlo && ./scripts/update_weekly.sh >> /tmp/uniqlo_update.log 2>&1
```

### 5.4 下架判定：什么会被标记，什么不会被标记

`--update` 只有在**该市场被完整采集**时才会判定下架，条件缺一不可：

| 条件 | 不满足时的后果 |
|---|---|
| 市场状态不是 `blocked_by_policy` / `failed` | 跳过 |
| 分页没有被 `--max-category-pages` 截断、也没有列表页失败（`discovery_complete`） | 跳过 |
| 没有用 `--max-products` 限制详情阶段 | 跳过 |
| 没有商品解析失败 | 跳过 |
| 已解析商品数 ≥ 目录发现数 | 跳过 |

不满足时会写 `delisting reconciliation skipped (原因)`，**不会**把缺失商品当成立即下架。

满足时的行为（已在真实数据库副本上验证，`tools/verify_delisting.py`）：

| 场景 | `is_listed` | `stock_status` | `variant_history` | `商品汇总` |
|---|---|---|---|---|
| 第一次没出现 | 1 → **0** | → `not_listed` | 新增 1 条 `delisted` | `listed_variant_count`→0，`purchasable`→0，`variant_count` 保留 |
| 再过一周还是没出现 | 保持 0 | 保持 `not_listed` | **不再新增**（0 条） | 不变 |
| 后来重新上架 | 0 → **1** | 跟随最新库存 | 新增 1 条 `relisted` | `listed`/`purchasable` 恢复 |

要点：

* **行永不删除**。`variant_count` 记的是历史累计行数，`listed_variant_count` 才是当前仍在售的变体数
  （这是本次新增的列）。已下架商品的记录仍可检索、仍保留最后一次采集的价格与库存。
* `availability_note` 里记的是**首次消失那次运行的 run_id**，不会被后续运行反复覆盖。
* `last_run_id` 保留"最后一次被看到"的运行，便于追溯；重新上架会刷新它。
* 每个市场跑完都会用变体表重算一次 `商品汇总`，所以下架后汇总里的"可购 N 件"会立刻归零，
  不会出现"明细已下架、汇总还显示在售"的矛盾。

### 5.5 运行产物与运维要点
* 日志：`output/logs/update_<时间戳>.log`（默认保留最近 12 份）。
* 状态：`output/update_status.json`（`run_at` / `exit_code` / `log`），方便监控脚本判断。
* 退出码：`0` 全成功，`3` 部分成功，`1` 有失败或一致性校验失败 —— 计划任务的“上次运行结果”会直接反映。
* 数据库自带历史：`runs`（每次运行的统计）、`variant_history`（价格/库存/上下架变动）、
  `conflicts`（同一键的旧数据被拒）、`crawl_log`（每个分类页/商品页/批次）。
* **每周全量更新时不要加 `--max-products`**：加了就会跳过下架判定（报告里会写明
  `delisting reconciliation skipped`），只适合调试。
* 想留 Excel 快照：加 `--snapshot`，会在 `output/snapshots/` 落一份带日期的 JSONL；
  但价格历史已由 `variant_history` 覆盖，通常不必每周都开。
* 建议在更新前备份一次数据库（30 MB 级，直接复制即可）：
  `copy output\uniqlo_current_all_markets.sqlite output\uniqlo_current_all_markets.bak.sqlite`
* 首次"全量周更"会把此前未采到的变体标成 `not_listed`（例如早期用 `--max-products` 采的库），
  这是预期行为；行不会被删除，历史仍在。

### 5.6 增量更新的两条实测记录

* 连续两次相同更新（数据未变）：第二次 `new=0, updated=0, delisted=0, history=0`，即完全幂等。
* 数据模型上修复了两个会导致"假变动"的问题：多裤长商品（PLD 010/020/030）与
  中国站同一商品多款式（颜色号重复）此前会撞键，现在分别在 `variant_key` 里加入
  PLD、并用颜色自身编码区分，跑一次后增量才真正干净。

## 6. 网页：本地预览与部署

```bash
cd output
python -m http.server 8000
# 浏览器打开 http://localhost:8000/web/
```

* **不要**双击 `index.html` 用 `file://` 作为正式验证方式：浏览器会阻止 `fetch()` 读取同级 JSON，
  页面会显示“数据文件加载失败”。这属于浏览器限制，不是采集失败。
  需要双击直接看，用下面的**便携版**。
* 站点是纯静态的：把整个 `web/` 目录放到任意静态托管（含子路径）即可，所有数据路径都相对
  `manifest.json` 解析。若要跨域托管数据，可在页面里设置
  `window.UNIQLO_WEB_CONFIG = { data_base_url: "https://cdn.example.com/uniqlo/", manifest_url: "..." }`，
  并配置正确的 CORS 头；默认推荐同源托管。
* 加载策略：先 `manifest` → 再 `summary` + `taxonomy` → 选定市场后加载该市场搜索索引 →
  展开某条记录时才加载对应详情分区。同一文件一次会话只请求一次。
* 页面能力：商品名/代码检索，市场单选 + 价格区间 + 颜色多选（选项随其它条件收敛）+
  部门/尺码/库存/分类/排序（收在「更多筛选」），分类树点击筛选，商品卡与完整记录，
  Excel 下载，以及“加载中 / 无结果 / 数据加载失败（可重试）/ 某市场采集不完整”等明确状态。
* 页面布局（按设计稿重做，响应式）：
  * **页头**只保留右上角「下载 Excel」一个按钮，其余统计信息都收进「档案总览」；
* 分类体系不再有独立的地区标签页：它跟随「筛选 · 市场」自动切换，
  上方只显示一行当前地区（全部市场时显示「全部市场 · 默认展示 UK」）；
  * **桌面端（≥1024px）**：左侧 3 栏是「筛选 + 分类体系」悬浮栏（sticky，可用 ✕ /
    「☰ 筛选 / 分类」收起或呼出，收起后目录占满整行），右侧 7 栏是检索 + 商品卡网格；
  * **移动端（<1024px）**：主体只有检索与商品卡，筛选和分类都收进左侧滑出抽屉（带遮罩）；
  * 商品卡只保留 **图片 / 商品名 / ID / 地区 / 价格 / 库存·详情**，左侧一条色条表示
    该商品的平均库存（绿=有货、黄=部分有货、红=缺货、灰=未知）；
  * 「库存/详情」按钮里是一个**按可购买变体占比填充的小方块**：高度 = 百分比，
    100% 与 0% 用中性灰，其余四档用渐变（<25% 红、25–50% 橙、50–75% 黄、>75% 绿），
    按钮后面不再附文字说明（占比在悬停提示里）；
  * **点商品名或「库存/详情」** 都会在卡片内展开**完整记录**：商品级信息 +
    颜色/尺码**圆角矩形选项卡**（紧凑排列，尺码上带库存圆点，可切换）+
    该变体的**全部字段**（54 项，两列网格，超长值可展开），卡片上删掉的信息都在这里；
  * 「数据集说明」「档案总览」默认收起，页面上不显示 01/02/03/04 这类章节编号。

#### 检索区布局

* 搜索栏左侧是筛选/分类开关：46×46 圆角方块，与搜索栏严格同高对齐；
  图标用 ssets/category-tree.svg（分类树图标），通过 filter 压成深灰而不是纯黑；
* 搜索栏不再有「商品名 / 代码」下拉：一个输入框里输入名称或代码都能命中
  （名称按包含匹配，代码按全等或 ≥3 位前缀匹配，两者任一命中即可）；
* 搜索栏下方是一行工具条：**价格区间 → 排序 → 件数**（件数贴右）；
* 价格区间从左侧筛选栏移到这条工具条里（`最低 — 最高` 两个输入框），不再占筛选栏空间；
* 价格区间依赖单一币种：**未选定具体市场时输入框禁用并置灰、不可输入**，切回「全部市场」会自动清空并在工具条下方提示；
* 商品卡：标题紧贴缩略图顶部与右侧，UNIQLO 图标固定在卡片右上角（绝对定位，不再单独占一行）。

#### 颜色筛选

* 两列色块：主体是对应色系的大色块，右侧是色系名，**不再显示件数**；
* 点击选中有两层反馈：浅绿底 + 绿色描边 + 右上角 ✓，以及一次"冒泡"扩散动画（`chip-bubble`）；
  再点一次取消；`prefers-reduced-motion` 下自动关闭动画；
* 「多色 / 其他」用纯文字按钮表示，不画色块。



* 搜索栏下方是一行「结果计数 + 排序」：左边 `7,381 件`，右边 `排序 [相关度 ▾]`，左右两端对齐；
* 排序支持：相关度、商品名 A→Z、售价 低→高、售价 高→低、采集时间 新→旧、库存状态；
  售价排序只在选定单一市场时可用（多市场币种不同，无法横向比较）；
* 按商品合并时，卡片级排序用的是该商品的最低价 / 最高价 / 最佳库存，保证卡片顺序干净；
* 价格是区间（如同一商品多色多价）时字号略小并允许折行，不会顶到「库存/详情」按钮。
* 卡片上的 ID 只显示 **6 位商品号**：E484164-000 → ID: 484164，
  u0000000076816 → ID: 76816；完整代码仍保留在「完整记录」的字段明细里。
  「代码」检索两种写法都能命中（484164、E484164-000、u0000000076816、76816）。

#### 颜色分面：主流色系映射表

颜色筛选**只给出主流色系大类**（不再展开到具体色号），共 13 个大类，每个大类后面是
它在当前筛选条件下的变体条数。判定依据是 `color_name` 里的英文 / 中文关键词
（不区分大小写），命中即归入该色系；缺少颜色名、只有纯数字色号的归入「多色 / 其他」。

| 色系 | 代表色 | 关键词（命中任一即归入） |
|---|---|---|
| 白色系 | `#f4f2ec` | `off white`、`white`、`ivory`、`cream`、`ecru`、`白`、`象牙`、`本白` |
| 黑色系 | `#111111` | `black`、`noir`、`黑`、`乌` |
| 灰色系 | `#9aa0a6` | `gray`、`grey`、`silver`、`charcoal`、`灰`、`银`、`炭` |
| 米色 / 驼色系 | `#d8c7a0` | `beige`、`sand`、`oatmeal`、`camel`、`khaki`、`米`、`驼`、`燕麦`、`卡其`、`杏` |
| 棕色系 | `#7a5230` | `brown`、`coffee`、`chocolate`、`棕`、`咖`、`褐`、`栗` |
| 红色系 | `#c62828` | `wine`、`burgundy`、`maroon`、`scarlet`、`red`、`红`、`酒红`、`枣` |
| 粉色系 | `#e784b0` | `pink`、`rose`、`粉`、`玫` |
| 橙色系 | `#e8720c` | `orange`、`apricot`、`rust`、`橙`、`橘` |
| 黄色系 | `#e6c200` | `yellow`、`mustard`、`lemon`、`黄`、`姜黄`、`芥末` |
| 绿色系 | `#2f8f43` | `green`、`olive`、`sage`、`mint`、`teal`、`绿`、`橄榄`、`军绿`、`青绿` |
| 蓝色系 | `#1c6fa8` | `blue`、`navy`、`indigo`、`denim`、`sky`、`蓝`、`藏青`、`藏蓝`、`靛`、`牛仔` |
| 紫色系 | `#6f42c1` | `purple`、`lavender`、`lilac`、`violet`、`紫`、`薰衣草` |
| 多色 / 其他 | `#b9b9b9` | 命中不了以上关键词（含缺少颜色名、只有纯数字色号） |

勾选某个大类即筛出该色系下的全部变体，可多选。

#### 库存/详情按钮

按设计稿：**1px 黑色描边 + 方形网点底纹 + 黑色粗体「库存/详情」**，没有额外文字说明。

* 网点为 6px 网格、3px 方块（SVG 图样），**整块铺满**；
* 彩色网点来自**同一条连续色带**（绿 `#2f9e44` → 黄绿 `#7bbf2a` → 黄 `#c9c020` →
  琥珀 `#e8b000` → 橙 `#ec8a00` → 橙红 `#e2570a`，色带总宽 250% 按钮宽）；
  按钮只显示其中 **40% 宽的一段**，按库存比例左右滑动：

  | 可购买占比 | 显示色带位置 | 观感 |
  |---|---|---|
  | 100% | 最左段 | 绿 → 黄绿 |
  | ~75% | 偏左 | 黄绿 → 黄 |
  | ~50% | 中间 | 黄 → 琥珀 |
  | ~25% | 偏右 | 琥珀 → 橙 |
  | > 0% | 最右段 | 橙 → 橙红 |
  | 0% | — | 灰色网点（无彩色） |

* 因此每个按钮本身都是**渐变**，只是同一色带的不同剪裁，而不是单色或"填色进度条"；
* 同色相内还有从左到右的明暗渐变（`62% → 44%` 亮度），保留设计稿的网点质感；
* 百分比与可购买数量放在按钮的 `title`（悬停提示）里。

### 6.1 分类体系的数量口径

目录树每个节点显示的是**该分类下官方目录里的商品数**（不是变体数），字段为 	axonomy.json 里的

ecord_count，旁边还有两个用于审计的字段：

| 字段 | 含义 |
|---|---|
| own_record_count | 该节点自身的目录查询结果（官方 productSum） |
| child_sum | 子节点 
ecord_count 之和 |
| count_source | catalogue（用自身查询）/ 
ollup_children（自身缺失时回退到子节点之和）/ 
one |

两点容易被误读，这里说清楚：

* **L1 部门数量不是 L2 相加**。CN 站一个商品会同时挂在多个 L2 分类下（例如「外套」和「AIRism」），
  相加会重复计数：女装 L2 相加 1762，而部门实际 995。所以部门数改为向官方目录**按部门代码单独查询**
  （1111WOMEN / 1111MEN / 1111KIDS / 1111BABY，共 4 个额外请求）。
* **部门之间会有重叠**。男女同款商品官方同时计入女装和男装，因此四个部门相加（995+889+259+98=2241）
  会大于 CN 去重后的商品数（1816）。这是站点口径，不是抓取错误。
* 早期数据库里部门数量是 0（旧版没取），此时 count_source 会变成 
ollup_children，
  保证前端不会显示 0；重新抓取一次即可变成 catalogue。

### 6.2 商品目录与检索：分页、多分类归属

**分页**：结果区按页显示，默认**每页 10 条**，分页栏可改成 20 / 50 / 100 / 全部，
并提供首页 / 上一页 / 下一页 / 末页与"跳至第 N 页"。改每页条数会回到第 1 页；
任何筛选条件变化都会重置分页。

**检索（关键词只匹配商品名）**：关键词输入框只比对 `product_name`，**不再**搜分类路径、
颜色、尺码或变体键。所以搜「袜子」只会出现商品名里带「袜子」的商品，不会把
「内衣 · 内裤 · 袜子」分类下的内衣一起带出来（CN 全量数据里：商品名含「袜子」1,504 条，
分类含「袜子」10,617 条，旧逻辑会多带出 7 倍无关记录）。

需要按代码定位单个 SKU 时用旁边的**「代码」输入框**：它精确匹配（前缀长度 ≥3 也可）
`cn_product_code`、`cn_variant_code`、`official_sku`、`official_l2_id`、`product_url_key`。

**分类树**：大类（L1）默认**收起**，点 `+` 展开；更深层级默认展开。

**颜色 / 尺码筛选（动态分面）**：两个下拉的候选项不是固定清单，而是**当前其它筛选
条件（关键词 / 市场 / 部门 / 分类路径 / 库存 / 价格）作用之后**的真实交集，每项后面带条数。
统计颜色时忽略颜色自身的选择、统计尺码时忽略尺码自身的选择（标准分面行为），
所以选完颜色后尺码会立刻收敛到该颜色真正有的码，反之亦然；若已选的值在新条件下消失，
会自动回退到"全部"而不是给出空结果。

**同款多色多码合并为一条**（默认开启，可用「按商品合并」复选框关闭）：

* 一条记录代表一个商品，颜色 / 尺码各一行**选项卡**；
* **默认值按库存水平挑**：优先 `in_stock`，其次 `low_stock → preorder → out_of_stock →
  not_listed → unknown`，同库存档再取价格低的那个；
* 选好颜色后，尺码选项卡上的小圆点显示**该颜色下每个尺码**的库存；
  点一个当前颜色没有的尺码会自动跳到有它的颜色；
* 条目左侧有一条**库存色条**（绿=有货、黄=少量、红=缺货、灰=未知），
  下方"当前选择：颜色 · 尺码 — 库存"同步刷新；
* 「展开完整记录」显示的始终是**当前选中的那个 SKU**，切选项卡会跟着换。

**条目缩略图**：每条记录左侧有一张商品图（88×112），`loading="lazy"` + 仅在当前页渲染时
才设置 `src`，所以只有真正被翻到的条目才会发起图片请求。

* 图片来源：CN 用官网图库的 `main/other{m}/1000/{n}.jpg`，取 **m 最大**的那张
  （该位置通常是纯衣物平铺图，不带模特）；其它市场用商品数据里的 `main_image_url`。
* CN 的图库编号没有接口可查，只能在源站逐级探测（`other{m}` 存在则 `n = m+1`），
  探测结果缓存在 `cache/thumbnails.json`，后续构建不再重复请求。
* **随包发布的范围**有两类：
  1. **所有 CN 商品**——`www.uniqlo.cn` 把图片以 `application/octet-stream` 返回，
     跨域 `<img>` 会被 Chrome 的 ORB 拦掉（`net::ERR_BLOCKED_BY_ORB`），
     所以 CN 不能直接引用官网地址，必须本地打包；
  2. **其它市场的已下架商品**——源站随时可能删图，打包后离线/日后仍可看。
  其余（UK/AU/US 在售）只引用官网 URL，由浏览器按需加载。
  `manifest.json` 的 `thumbnails.local_count` 给出实际打包数量。
* 打包的图会用 Pillow 降采样到 220px（原图 1000px，实际只显示 96px），
  单张约 15 KB；没装 Pillow 就保留原图（会大很多）。
* 图片若在源站已删除，会退回该商品的 `main/first` 主图；主图也没有时前端隐藏图片位，
  不会出现破图。
* 全部清单写在 `data/thumbnails.json`（`{region|product: {url, local}}`），
  单个商品查一次，不影响搜索索引体积。
* 想跳过这一步：`--skip-thumbnails`（网页就没有图）。

**只补缩略图（不重抓商品清单）**：图片源返回 567/429 时下载会中止，已完成的文件保留。
缺图时运行下面这条命令即可补齐——它只读现有 SQLite 的 products 表（不发任何清单请求）、
复用 `cache/thumbnails.json` 的探测结果、只下载缺失的文件（已有的不会重复下载），
补齐后重建 `output/web`（manifest 的 thumbnails 计数随之更新），加 `--portable-bundle`
还会顺带重建便携包：

```bash
python tools/update_thumbnails.py --output-dir output --portable-bundle
# 遇到限流可自动等一会儿再试几轮：
python tools/update_thumbnails.py --output-dir output --portable-bundle --rounds 3 --round-wait 60
```

* 它不会调用采集接口、不会写数据库、不会重建 Excel；
* 这次一个都没补到时（源站还在限流）会跳过网页重建并返回退出码 3；
* 已补齐数量 / 还缺多少会写进日志；还缺时过一会儿再跑同一条命令即可。

**567 / 429 是什么**：CN 图片源（`www.uniqlo.cn/hmall/test/...`）对「没有浏览器样式的请求头」的
GET 会直接回 567（返回一小段 HTML 而不是图片）——`download_missing_thumbnails` 以前只带默认
requests UA，所以批量下载一开始就全军覆没。现在下载请求带上了
`Referer: https://www.uniqlo.cn/`、Chrome 的 `User-Agent` 和 `Accept: image/...`，
实测同一张图由 567 变成 200。若这样仍出现 567/429，才是源站按 IP 的临时限流：
等几分钟重跑同一条命令，或在 Clash 里换一个出口节点/关掉系统代理再试即可。

**一个商品同时出现在多个分类页**——这是官网的常态（例如既挂在「外套」又挂在
「AIRism」或某个联名系列）。旧版只记录最深的那个分类路径，于是用另一个分类名
检索会得到 0 条。现在的处理分三层：

1. **采集期记录全部归属**：`variants.category_paths` 保存该商品出现过的所有分类页面
   （`A > B | C > D | …`，去重、主分类在最前），Excel 与网页都带上这一列。
2. **检索时匹配全部归属**：「分类路径」输入框与关键词检索都会同时匹配
   `category_path` 与 `category_paths`，所以用任一个分类名都能命中。
3. **分类页名根本不存在时自动回退**：有些分类是站点单开的"系列/合集"页，
   或者采集深度只到 L2 因而没有 L3 路径。点击这类节点若筛不出结果，前端会自动
   回退到最近一个有结果的上级分类，并在结果区上方明确提示
   「某某分类没有独立商品记录，已显示上级分类某某的结果」，而不是显示空白。
4. **同名分类按整条路径隔离**：很多分类在多个部门下重名（CN 里
   「内衣 · 内裤 · 袜子」同时存在于女装 / 男装 / 童装，「配件」存在于三个部门）。
   树里点击节点时写入的是**整条路径**（`男装 > 内衣 · 内裤 · 袜子`），筛选按
   `>` 分段逐级比对，因此不会再串到 `女装 > 内衣 · 内裤 · 袜子`。
   只有不带 `>` 的自由输入才保持宽松的子串匹配。

   实测（CN）：`女装 > 内衣 · 内裤 · 袜子` 3,655 条、`男装 > …` 3,917 条、
   `童装 > …` 725 条，三者互不串；旧逻辑按叶子名会一次返回 8,297 条。
   确实同时挂在两个部门的商品（例如 HEATTECH 袜子，`category_paths` 里同时有
   女装和男装两条路径）会在两边都出现，但结果卡片显示的是**当前筛选命中的那条路径**，
   并标注「共 N 个分类」，不会再让人误以为是分类错了。

回填 `category_paths` 需要重新跑一次采集（列表页有缓存，通常比首次快很多）：

```bash
python -m src.main --markets UK,AU,US,CN --output-dir output --build-web --portable-bundle --update
```

### 6.3 便携版（压缩包发送 / 双击打开，无需服务器）
```bash
# 抓取时一起生成
python -m src.main --markets UK,AU,US,CN --build-web --portable-bundle

# 或者从已有的 output/web 单独重建（不用重新抓取）
python tools/build_portable.py output
```

产物：

```text
output/uniqlo_web_portable/          # 可直接双击的目录
├── index.html
├── assets/{styles.css,app.js}
├── data/**.js                       # 注意：全部是 .js，不是 .json
├── downloads/uniqlo_current_all_markets.xlsx
└── README_便携版.txt
output/uniqlo_web_portable.zip       # 28.6 MB（全量目录；解压后约 470 MB）
```

**为什么能双击打开**：`file://` 页面禁止 `fetch()` 读本地 JSON，但允许加载 `<script>`。
便携版把每个 `data/*.json` 改写成同名 `data/*.js`，内容是
`window.__UQ_DATA["records/CN/women.json"] = …`；`app.js` 在 `location.protocol === 'file:'`
（或 `UNIQLO_WEB_CONFIG.portable`）时改走动态 `<script>` 按需加载。页面结构、搜索、筛选、
懒加载行为与联网版完全一致，`index.html` 里依旧没有任何商品数据。

已验证（Chromium，`file://` 实测）：4 个市场 29,686 条变体全部加载正常、0 控制台错误、
0 请求失败；切到 CN 后按 `644513`（`cn_variant_code`）能精确命中 1 条，展开“完整记录”时
按需加载对应分区脚本也正常。

注意事项：

* 必须**整体解压**，`data/`、`assets/` 与 `index.html` 保持同级；只发 `index.html` 是不行的。
* zip 用了 deflate，JSON 压缩比约 12.7×；微信/邮箱对单文件大小有限制时可直接改成分卷或网盘。
* 便携版数据目录里**不要**混入 `.json`——那些文件在 `file://` 下读不到（校验函数会直接报错）。
* 便携版和 `web/` 用的是同一份数据、同一次构建，计数一致（由 `validate_portable_bundle` 复核）。

## 7. 部署到公网（免费、长期可用）

### 7.1 先看体积，再选平台

当前构建（4 市场全量）：**77 个文件 / 约 405 MB**，最大单文件是
`downloads/uniqlo_current_all_markets.xlsx`（30.3 MB），其它大块是各市场搜索索引
（分片后每片 ≤ 20 MB）和分区 JSON（每片 ≤ 5 MB）。

| 平台 | 免费额度 | 单文件限制 | 本站能否直接放 | 备注 |
|---|---|---|---|---|
| **GitHub Pages** | 站点 ≤1 GB，仓库建议 ≤1 GB，流量软限 100 GB/月 | 100 MB | ✅ **405 MB 开箱可用** | 永久免费，最省心；仓库历史要管住 |
| **Cloudflare Pages** | 带宽不限、500 次部署/月、2 万文件 | **25 MiB** | ⚠️ Excel 30.3 MB 超限 | 加 `--no-web-workbook` 去掉工作簿即可 |
| Netlify | 100 GB 带宽/月 | 较大 | ✅ | 超流量会停站，不如前两个"永久" |
| Vercel | 100 GB 带宽/月 | 较大 | ✅ | 同上，且 Hobby 条款限制商用 |
| jsDelivr / GitHub CDN | 单文件 20 MB | 20 MB | ❌ | 只适合当图床，不适合整站 |

**结论**：数据这个体积，**首选 GitHub Pages**；想要"流量无限 + 不带仓库历史"就用
**Cloudflare Pages + `--no-web-workbook`**（此时网页上的 Excel 下载按钮会自动隐藏）。

### 7.2 每次手动更新后的同步流程（4 步）

```bash
# 1) 更新数据（这一步已经会重建 Excel / 网页 / 便携包）
python -m src.main --markets UK,AU,US,CN --output-dir output --build-web --update

# 2) 部署前体检（体积、单文件上限、manifest 里声明的文件是否都在）
python tools/check_deploy.py output --host github

# 3) 发布（二选一）
#   GitHub：gh-pages 只放最新站点；main 追加版本记录（源码 + releases/ + VERSION_LOG.md）
#   代理自动检测（环境变量 / Windows 系统代理 / Clash 常见端口），也可加 --proxy <url> 或 --proxy none
python tools/publish.py --remote https://github.com/<你>/<仓库>.git
#   Cloudflare Pages（不涉及 git 分支）
python tools/deploy_web.py --target cloudflare --project uniqlo-catalogue

# 4) 校验线上版本是不是刚更新的那一次
python tools/web_version.py output --url https://<你的站点>/
```

第 4 步会拉取线上的 `data/manifest.json`，对比 `generated_at` 与 `run_id`，输出
`IN SYNC` / `OUT OF SYNC`——这是判断"同步成功没有"最可靠的方式。

### 7.3 GitHub Pages 首次配置

**要不要先把整个项目传到 GitHub？不需要。** 推送的只有 `output/web` 的内容。

| 需要 | 说明 |
|---|---|
| 一个 GitHub **空仓库** | 仓库必须先在 GitHub 上存在，`git push` 才有目标。建仓库时**不要**勾 README / .gitignore / license |
| 推送权限 | HTTPS 用 Personal Access Token（勾 `repo` 权限）当密码；或改用 SSH 地址 `git@github.com:<user>/<repo>.git` 并配好 SSH key |
| 本机 `git` | 工具会先用 `git ls-remote` 验证仓库可达，再推送 |
| 不需要 | 源码、`output/*.sqlite`、`cache/`、`tests/` —— 都不会进仓库 |

三步走：

1. GitHub → **New repository** → 只填名字 → Create（保持全空）。
2. 发布（工具把 `output/web` 推到 `gh-pages`，同时把版本记录写到 `main`）：
   ```bash
   python tools/publish.py --remote https://github.com/<你>/<仓库>.git
   ```
   只想推站点、不写版本记录时仍可用：
   ```bash
   python tools/deploy_web.py --target github --remote https://github.com/<你>/<仓库>.git
   ```
   仓库不存在 / 没权限时它会直接说明原因并列出要补的两件事，不会推到一半才失败。
3. 仓库 `Settings → Pages → Build and deployment → Source` 选
   **Deploy from a branch → `gh-pages` / (root)**，等 30–90 秒，
   再用 `python tools/web_version.py output --url https://<你>.github.io/<仓库>/` 校验。

**token 放哪里**（`git push` 要认证，token 就是密码）：

| 方式 | 怎么做 | 适合 |
|---|---|---|
| ✅ **Git Credential Manager（推荐）** | 第一次推送时如果弹出"Select a credential helper"，选 **manager** 并勾选"Always use this from now on"；之后 git 会用浏览器完成 GitHub 授权，**根本不需要手建 token** | 绝大多数情况 |
| ✅ 让 git 自己问（PAT） | 弹窗时用户名填 GitHub 用户名、密码位置粘 PAT；Windows 会存进「凭据管理器」 | 没有浏览器授权条件时 |
| ✅ 环境变量（免交互） | `$env:GITHUB_TOKEN = 'ghp_xxx'`（只对当前终端会话生效）后再跑部署命令；工具自动用 `GIT_ASKPASS` 注入，**令牌不会出现在命令行和日志里** | 脚本/定时任务 |
| ✅ 永久记住 | `git config --global credential.helper manager`（Git for Windows 默认已开） | 长期使用 |
| ✅ 用 SSH 代替 | `--remote git@github.com:<你>/<仓库>.git` + 配好 SSH key，完全不需要 token | 有 SSH key 时 |
| ❌ 绝对不要 | 写进 URL（`https://ghp_xxx@github.com/...`）、写进 `--remote` 参数、写进脚本/配置文件或仓库 | —— |

工具的远程检查阶段会设 `GIT_TERMINAL_PROMPT=0`（避免无人值守时卡在输入提示），
所以**第一次授权请在工具外面手动做一次**：`git ls-remote <仓库地址>`，让 GCM 弹浏览器登录；
之后再跑部署命令就一路畅通。

工具会主动拦截第 5 种情况：如果 `--remote` 里带 token，它会拒绝执行并说明原因
（URL 会进 shell 历史、进程列表和日志）。打印命令时也会把 URL 里的凭据打码成 `https://***@…`。

**远程检查的几种结果**（`git ls-remote` 的退出码容易被误读）：

| 现象 | 含义 | 处理 |
|---|---|---|
| `ls-remote` 退出码 **2**，无输出 | 仓库存在、可访问，但**还没有任何提交**（刚建的空仓库） | **正常**，继续部署即可；工具会创建 `gh-pages` |
| 128 + `Repository not found` | 仓库不存在，或是私有仓库而当前凭据无权访问 | 检查仓库名拼写；私有仓库要带 token |
| 128 + `Authentication failed` | token 无效/过期/权限不足 | 重新生成 PAT，勾 `repo`（Fine-grained 需 `Contents: Read and write`） |
| 128 + `Could not resolve host` | 网络/代理问题 | 设 `HTTPS_PROXY` 后重试 |
| 想跳过检查 | 离线或代理环境 | 加 `--skip-remote-check` |

部署成功后 Pages 地址形如 `https://<用户名>.github.io/<仓库名>/`（仓库名含下划线也照常可用）。

**推送被断开怎么办**（`fatal: the remote end hung up unexpectedly` 之后又出现
`Everything up-to-date`）：

这两句连在一起通常意味着**服务端其实已经收到提交，只是回执在断线时丢了**，
于是重试时 git 认为"没什么可推的"。先别急着重传，直接问服务器：

```bash
git ls-remote --heads https://github.com/<你>/<仓库>.git
```

* 输出里出现 `refs/heads/gh-pages` → **数据已经在仓库里**。看不到文件是因为
  Code 页默认显示 `main` 分支（空仓库没有 main），在页面左上角的**分支下拉里选
  `gh-pages`** 就能看到 `index.html` 和 `data/`；接着去 Settings → Pages 选这个分支。
* 没有任何输出 → 推送确实没落地，重跑部署命令。

工具现在会自动做这件事：推送失败后仍会 `git ls-remote --heads` 核对服务端，
比对它和本地提交的 SHA，输出 `✓ 服务端 gh-pages = xxxxxxx，与本地提交一致`
或 `✗ 推送没有落地`，所以不必靠 git 的报错来猜。

如果确认没落地，按顺序试：重跑一次（工具已自动加 `http.postBuffer` 与
`http.version=HTTP/1.1`）→ 断开 VPN/代理 → 改用 SSH 地址 →
用 `--no-web-workbook` 把站点从 400 MB 减到约 375 MB 再推。

脚本的做法：在临时目录 `git init`，把 `output/web/*` 拷进去，加一个 `.nojekyll`
（否则 GitHub 的 Jekyll 会吞掉以 `_` 开头的路径），提交成**孤立的一次提交**再
`git push --force` 到 `gh-pages`。这样：

* `output/` 里的 SQLite（200+ MB）和缓存**永远不会进仓库**；
* `gh-pages` 历史始终只有一个提交，不会随着每周更新无限膨胀。

**版本记录放在 `main`（推荐用 `tools/publish.py`）**：每次发布在 `gh-pages` 推送完成后，
再向 `main` 追加一个提交（并打 `release-<YYYYMMDD-HHMMSS>` 标签），内容为：

| `main` 里的路径 | 内容 |
|---|---|
| `src/`、`tools/`、`tests/`、`scripts/`、`config/`、`docs/`、`etc/`、`audit/` | 发布时的源码快照（不含 `output/`、`cache/`、`data/`） |
| `releases/<run_id>/release.json` / `release.md` | 本次发布的记录：数据版本、发布时间、商品/变体数、网页体积、manifest 与 index.html 的 SHA256、gh-pages 提交 |
| `releases/<run_id>/manifest.json`、`summary.json` | 当时的 manifest / summary 快照，便于回溯与校验 |
| `VERSION_LOG.md` | 所有版本的汇总表（按发布时间倒序） |

几个约束：

* `manually update.txt`（本地发布笔记）与 `etc/aau_token` 等含凭据的文件**不会**进 `main`；
  提交前还会扫描可疑 token，发现就中止（避免把凭据推到公开仓库）；
* main 的 commit 信息会自动对比“这次源码 vs 上次发布”，把改动文件写进 commit（标题带
  `· 页面改动 N 项`，正文按 页面/工具/测试/文档 分组列出文件）；也可以 `--message "自定义标题"` 覆盖标题，
  `--notes "备注"` 写进版本记录；
* 代理自动检测：优先环境变量（`HTTPS_PROXY` 等），其次 Windows 系统代理（Clash Verge 打开
  “系统代理”时通常就是 `http://127.0.0.1:7897`），最后探测常见本地端口（7897 / 7890 / 7891 /
  7892 / 1080 / 10808 / 10809 / 2071 / 2080）。检测到后自动注入 `HTTP(S)_PROXY`，clone / push /
  ls-remote 全部走代理；可用 `--proxy http://127.0.0.1:7897` 指定，`--proxy none` 强制直连；
* 只推站点不写记录：`python tools/publish.py --remote <repo> --skip-pages`（只写 main）/ `--skip-main`（只推站点）；
* 演练（不 clone / commit / push）：`--dry-run`；
* 仓库 Settings → Pages 的分支仍然选 `gh-pages`；`main` 只用于看历史和源码；
* 若想把某次发布**回滚**：本地切到对应 `release-*` 标签的 `main` 提交，重新生成/检出后重跑 `publish.py` 即可（版本记录里留有 manifest/summary 与校验值）。

### 7.4 Cloudflare Pages 首次配置

```bash
# 一次性登录（浏览器授权）
npx wrangler login

# 之后每次更新
python -m src.main --markets UK,AU,US,CN --output-dir output --build-web --update --no-web-workbook
python tools/deploy_web.py --target cloudflare --project uniqlo-catalogue
```

不想装 Node 也可以：Cloudflare 控制台 → **Workers & Pages → Create → Pages →
Upload assets**，把 `output/web` 整个目录拖进去（同样要先加 `--no-web-workbook`，
否则 30 MB 的 Excel 会被拒）。站点域名形如 `https://uniqlo-catalogue.pages.dev/`。

### 7.5 几个容易踩的坑

* **只部署 `output/web/`**，不要把 `output/` 整个目录推上去（SQLite 237 MB、缓存 95 MB）。
  `.gitignore` 已经忽略了 `output/`，所以用 git 提交整个仓库也不会误传。
* **子路径部署没问题**：所有数据路径都相对 `manifest.json` 解析，`https://user.github.io/repo/`
  这种子目录直接可用。
* **改了数据要重新部署**，浏览器缓存通常只缓存 HTML/CSS/JS；JSON 文件名不变，
  所以上线后如果看到旧数据，强刷一次（Ctrl+F5）。`web_version.py` 能立刻区分
  "没传上去" 和 "浏览器缓存"。
* **单文件上限**：给 CF 用的构建必须 `--no-web-workbook`；GitHub Pages 无此问题。
* **搜索索引分片**：单个市场索引超过 20 MB 会自动拆成
  `search-index/CN.json` + `CN-2.json`…，`manifest.json` 的 `parts` 列出全部片段，
  前端依次加载后拼接，所以不会撞任何平台的单文件上限。
* **带宽**：首页只加载 manifest + summary + taxonomy（约 100 KB）；切到某市场才拉该市场索引
  （13–31 MB）；展开记录才拉分区。桌面端体验正常，移动端首次切市场会等几秒。
* 数据是公开商品信息，不含个人信息；`crawl_report.json` 里也没有 Cookie/令牌。

### 7.6 想完全自动？可选 GitHub Actions

如果以后不想手动跑部署，把下面这个 workflow 加到仓库即可（手动触发或在 push 时触发）：

```yaml
name: deploy-web
on: { workflow_dispatch: {} }
jobs:
  deploy:
    runs-on: ubuntu-latest
    permissions: { contents: write }
    steps:
      - uses: actions/checkout@v4
      - name: publish web/ to gh-pages
        uses: peaceiris/actions-gh-pages@v4
        with:
          github_token: ${{ secrets.GITHUB_TOKEN }}
          publish_dir: ./output/web
```

但注意：**数据更新本身仍然在你自己机器上跑**（要过 robots/限速），Actions 只负责把已有的
`output/web` 推上去；而且仓库里需要有 `output/web`（约 400 MB），所以更常规的做法还是本地
一条命令部署。

## 8. 一致性、去重与增量

* 唯一事实来源是 `output/uniqlo_current_all_markets.sqlite`；Excel 与 `web/data/**` 都由它生成。
* 构建时校验：`分区记录数之和 = 数据库变体数 = Excel 明细行数 = manifest.total_records`，
  任一不等即写错误到 `crawl_report.json` 并以非零退出码结束。
* 去重以 `variant_key` 为主键；若同一键采集到更旧的记录，会写入 `conflicts` 表并在日志里报告，
  绝不静默覆盖。
* `--resume` 依据 `tasks` 表跳过已成功商品；`--snapshot` 把本次变体另存为带日期的 JSONL。
* “目录中没找到”不等于“下架”：若某市场的分类采集失败，报告会标记该市场不完整，
  不会据此推断商品状态。

## 9. 合规与限流

* 启动即读取各站 `robots.txt`。默认**严格遵守**：CN 站点 `Disallow: /` 时直接阻断并记 `blocked_by_policy`。
* 唯一的例外是 `markets.yaml` 中 `respect_robots: false` 的市场（当前只有 CN，且由使用者明确要求）：
  覆盖会打 WARNING、写进 `crawl_report.json` 的 `policy_overrides`，并在报告里附上 robots.txt 的原文结论。
* 任何情况下都不绕过登录、验证码、账户或支付接口；不使用代理轮换、指纹伪装或 UA 欺骗来规避封锁。
* 同域请求串行限速（默认 0.25 s 间隔，3 并发），单请求硬超时 45 s（防 CDN tarpit）。
* 仅对超时/连接错误/5xx 做有限指数退避；遇 `403/429/451` 立即停止相应市场并记录。
* 不登录、不加购物车、不下单、不请求账户接口；缓存只保存公开响应，不含 Cookie/令牌。
* 不下载、不再托管官方商品图片，只保留图片 URL 供核验。

## 10. 测试与自检工具

```bash
python -m pytest                      # 77 个离线单元测试
python tools/inspect_output.py output  # 打印三张表行数、manifest 计数、分区重读校验
python tools/serve_and_check.py output 8765  # 起本地 HTTP 并模拟浏览器逐个加载数据文件
```

测试覆盖：URL 解析（两种 URL 体系、前导零、非 `/00` 路径后缀）、`variant_key` 生成与转义、
价格解析与折扣计算、促销价/原价区分、缺失价格不为 0、部门与尺码类型标准化（含儿童年龄码）、
库存状态映射（`unknown` 不等于有货）、变体记录构建（不做笛卡尔积、无颜色/尺码商品保留）、
robots.txt 解析与 CN 策略门禁、网页分区路径解析、分区缺失/绝对路径/记录数不符的校验。
测试全部离线，使用 `tests/fixtures/` 中经脱敏的少量真实响应。

## 11. 工程结构

```text
config/markets.yaml        四市场配置（站点、币种、API、模板、限速、缓存）
docs/site_notes.md         侦察记录：robots、接口、字段映射、已验证/未验证
src/main.py                CLI 与流水线编排
src/config.py              配置加载
src/discovery.py           分类发现、分页遍历、商品去重、日志
src/fetcher.py             HTTP：缓存、限速、重试、超时、大小上限、robots 门禁
src/models.py              数据模型与规范列定义（Excel/SQLite/网页共用）
src/normalizer.py          字段清洗、variant_key、价格、库存状态、尺码类型
src/builder.py             解析结果 → 变体记录 / 商品汇总
src/storage.py             SQLite 规范化存储、审计 JSONL、续跑标记、冲突记录
src/workbook.py            Excel 三表生成
src/web_catalog.py         manifest / summary / taxonomy / 索引 / 分区生成与校验
src/adapters/base.py       适配器接口
src/adapters/uniqlo_global.py   UK/AU/US 共享实现（配置驱动）
src/adapters/uniqlo_cn.py       中国大陆独立实现（策略门禁 + 未验证映射）
src/web_assets/            index.html / styles.css / app.js 源文件（构建时复制到 web/）
src/utils/                 URL、限速、robots、日志
tests/                     单元测试与脱敏 fixtures
tools/inspect_output.py    交付物自检（表行数、manifest 计数、分区重读）
tools/serve_and_check.py   本地 HTTP 预览 + 浏览器式加载校验
tools/build_portable.py    从 output/web 重建便携版目录与 zip
tools/verify_portable.py   用真实浏览器以 file:// 打开便携版并断言可用
tools/verify_delisting.py  在数据库副本上演练下架/再上架/重复判定
tools/check_deploy.py      部署前体检（体积、单文件上限、manifest 路径）
tools/web_version.py      对比本地与线上 manifest 版本（判断同步是否成功）
tools/deploy_web.py      一键部署到 GitHub Pages / Cloudflare Pages（含体检）
```

## 12. 新增销售地区

1. 在 `config/markets.yaml` 增加一个市场块（站点、语言、币种、API 基址、URL 模板、限速）。
2. 若 URL/字段体系与国际站一致，只需配置 `adapter: uniqlo_global`；
   若不同（如 CN），在 `src/adapters/` 新增适配器并在 `src/discovery.py` 的 `ADAPTERS` 注册。
3. 跑 `--max-products 20` 验证字段，再把结论补进 `docs/site_notes.md`。










