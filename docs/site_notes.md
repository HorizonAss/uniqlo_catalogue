# Site notes — UNIQLO UK / AU / US / CN reconnaissance

**Observation window:** 2026-10-22 (UTC), from a single host, plain HTTP client
(`requests`, desktop Chrome user agent), no login, no cookies, no proxies.
**Scope:** every statement below was produced by an actual request/response pair.
Anything not observed is explicitly marked **UNVERIFIED**.

Raw captures used for the fixtures live in `tests/fixtures/` (trimmed and
de-sensitised).

---

## 1. robots.txt

### www.uniqlo.com (selected by UK / AU / US)

`GET https://www.uniqlo.com/robots.txt` → `200 text/plain`, 14,095 bytes, one
`User-Agent: *` group.

Rules that matter for this project:

```text
User-Agent: *
Disallow: /*?categoryIds=
Disallow: /*?flagCodes=
Disallow: /*?inventoryCondition=
Disallow: /*?priceRanges=
Disallow: /*?sizeCodes=
Disallow: /*?storeId=
Disallow: /*/*/cart
Disallow: /*/*/cms/
Sitemap: https://www.uniqlo.com/uk/sitemap_gb-en.xml
Sitemap: https://www.uniqlo.com/uk/sitemap_gb-en_l3_hreflang.xml
Sitemap: https://www.uniqlo.com/au/sitemap_AU_pdp.xml
Sitemap: https://www.uniqlo.com/au/sitemap_AU_PLP.xml
Sitemap: https://www.uniqlo.com/us/sitemap_us-en.xml
Sitemap: https://www.uniqlo.com/us/sitemap_us-en_l3_hreflang.xml
... (172 Sitemap: lines in total)
```

Consequences applied in code:

* product detail paths (`/{market}/{lang}/products/...`) and the commerce API are
  **allowed**;
* crawl-delaying or filtering query parameters listed above are never generated
  by this crawler;
* the declared sitemaps are treated as an explicit invitation and are the
  secondary discovery route.

### www.uniqlo.cn (China)

`GET https://www.uniqlo.cn/robots.txt` → `200 text/plain; charset=utf-8`

```text
User-Agent: Googlebot
Allow: /

User-Agent: Bingbot
Allow: /

... (other named search engines) ...

User-Agent: *
Disallow: /
```

**The generic `*` group disallows everything.** `src/adapters/uniqlo_cn.py`
therefore refuses to crawl CN and reports `blocked_by_policy` in the crawl log
and in `crawl_report.json`. No workaround (proxy rotation, UA spoofing, header
fiddling) is implemented anywhere in this project.

---

## 2. HTML pages: what a plain HTTP client actually gets

| URL | Status | Observation |
|---|---|---|
| `https://www.uniqlo.com/uk/en/products/E487518-000/00?colorDisplayCode=09&sizeDisplayCode=003` | 200 | 1,066,546 bytes SSR HTML |
| `https://www.uniqlo.com/uk/en/products/E488520-000/00?...` | 200 | 1,065,863 bytes SSR HTML |
| `https://www.uniqlo.com/au/en/products/E483281-000/00?...` | 200 | 1,040,879 bytes SSR HTML |
| `https://www.uniqlo.com/au/en/products/E483419-000/00?...` | 200 | 1,018,926 bytes SSR HTML |
| `https://www.uniqlo.com/us/en/products/E486172-000/00?...` | 200 | 999,244 bytes SSR HTML |
| `https://www.uniqlo.com/us/en/products/E484996-000/00?...` | 200 | 972,625 bytes SSR HTML |
| `https://www.uniqlo.com/uk/en/` | **403** | Akamai `Access Denied` (Reference #18.…) |
| `https://www.uniqlo.com/uk/en/men` | **403** | same |
| `https://www.uniqlo.com/us/en/men` | **403** | same |
| `https://www.uniqlo.com/au/en/` | **403** | same |
| `https://www.uniqlo.cn/product-detail.html?productCode=u0000000067702` | 200 | 6,425 bytes SPA shell, **no product data** |
| `https://www.uniqlo.cn/` | 200 | SPA shell |

Findings:

1. **Product detail pages are readable**, category/landing pages return 403 to a
   non-browser client. Category walking over HTML is therefore *not* used.
2. Product detail HTML embeds the full SSR state:
   `window.__PRELOADED_STATE__ = {...}` (955,311 bytes of JSON for the UK
   example) with `entity.pdpEntity["E487518-000-00"].product`, containing
   `name`, `colors[]`, `sizes[]`, `prices`, `breadcrumbs`, `images`,
   `composition`, `designDetail`, `representative.l2Id`, `representative.sales`.
   This is the **`embedded_json` fallback** the adapter can use; it is not the
   primary route because it costs ~1 MB per product.
3. The size chips in the SSR HTML are rendered inside *skeleton* placeholders
   (`class="skeleton …"`, `aria-disabled="false"`), i.e. per-size availability is
   **not** in the HTML — it is fetched client-side. The preloaded state contains
   no stock fields either (`storeStock.stock` is `{}` until a store is chosen).
4. The China page body is a SPA shell (`<div id="global-scripts">`, one JS bundle
   reference, no product JSON), which is consistent with the earlier finding
   that CN cannot be parsed without a browser — and CN is policy-blocked anyway.

---

## 3. The public commerce API (UK / AU / US)

### 3.1 How it was found

The site's own client bundle references the API family and the header contract:

```js
// https://www.uniqlo.com/uk/en/navigation/main-a299f123142d90147d2d.js
T = function (e, t, r) {
  return "/" + countryPath(e) + "/api/" + (isNative ? "native-app" : "commerce") + "/v5/" + t;
};
...
c = Object.assign(null != c ? c : {}, { "x-fr-client-version": clientVersion });
I ? a = { ...a, cid: O } : c = { ...c, "x-fr-clientid": O };
a = Object.assign({}, a, { httpFailure: "true" });
...
clientID: (w = {}, w[brand.UQ] = "uq.gb.web-spa", w),
```

`x-fr-clientid` is a **public, static client identifier** published in the
client-side bundle (`uq.gb.web-spa` for UK, `uq.us.web-spa` for US,
`uq.au.web-spa` for AU). It is *not* a session, login or API secret; no cookie,
bearer token or account is involved, and the endpoints answer identically for an
anonymous client. It is stored in `config/markets.yaml` and can be changed
without touching code.

Without the header the API answers:

```json
HTTP 400
{"status":"nok","error":{"code":0,"details":[{"message":"invalid or missing client id"}]}}
```

### 3.2 Catalogue / listing endpoint — **VERIFIED**

```text
GET {api_base}/products?path={comma-separated taxonomy ids}&limit={1..100}&offset={n}&httpFailure=true
Header: x-fr-clientid, x-fr-client-version
```

Example (UK): `…/uk/api/commerce/v5/en/products?path=&limit=3&offset=0` →
`200`, `application/json`

```json
{"status":"ok","result":{
  "aggregations":{"colors":[...],"sizes":[...],"plds":[...],
                  "tree":{"genders":[{"id":37267,"name":"WOMEN"},…],
                          "classes":[…],"categories":[…],"subcategories":[…]}},
  "pagination":{"total":1447,"offset":0,"count":3},
  "items":[{"productId":"E493511-000","priceGroup":"00","name":"KAWS UNIVERSE UT Graphic T-Shirt",
            "genderName":"Men","genderCategory":"MEN","sizeGender":"MEN",
            "colors":[{"code":"COL00","displayCode":"00","name":"WHITE",…}],
            "sizes":[{"code":"SMA001","displayCode":"001","name":"XXS",…}],
            "prices":{"base":{"currency":{"code":"GBP","symbol":"£"},"value":19.9},…},
            "images":{"main":{…},"chip":{…},"sub":[…]},
            "representative":{…},"promoText":null,"storeStockOnly":false}],
  "relaxedQueries":[],"relaxedQueryItems":[]}}
```

Field notes:

* `path` takes **taxonomy ids**, not slugs. Verified totals (2026-10-22):

  | request | total |
  |---|---|
  | `path=` (UK) | 1447 |
  | `path=37267` (UK women) | 821 |
  | `path=37267,37271` (UK women + outerwear) | 84 |
  | `path=` (US) | 1303 |
  | `path=` (AU) | 1328 |
  | `path=women`, `path=women/outerwear`, `path=Women` | 0 (invalid syntax) |

* `pagination.total` is the node's product count; paging is `limit` + `offset`
  with `count` as the number of items in the page (max 100 per request).
* The `aggregations.tree` of a filtered request returns the **children** of that
  node, which is what `discover_categories()` walks
  (`genders → classes → categories → subcategories`).
* Observed limitation: for UK `path=` the root reports `total = 1447` while the
  union of `productId`s collected over 15 offset pages is 1388 (≈96%). Offset
  paging over a re-sorted result set drops the difference; it is recorded in
  `crawl_report.json` rather than hidden. No brute-force id enumeration is used
  to fill the gap (README §4.1 explicitly forbids that).

### 3.3 Variant / price / stock endpoint — **VERIFIED**

```text
GET {api_base}/products/{productId}/price-groups/{priceGroup}/l2s
    ?withPrices=true&withStocks=true&httpFailure=true
```

Example (UK, `E487518-000`, priceGroup `00`) → `200`, 14,035 bytes:

```json
{"status":"ok","result":{
  "l2s":[{"color":{"code":"COL09","displayCode":"09"},
          "communicationCode":"487518-09-001-000",
          "pld":{"code":"PTB000","displayCode":"000"},
          "size":{"code":"SMA001","displayCode":"001"},
          "l2Id":"09465628","alterations":{},"sales":true,"salesType":"NORMAL",
          "searchInStoresAvailable":true,"isReturnable":true,
          "flags":{"priceFlags":[],"productFlags":[]}}],
  "bookingCenters":[{"id":"124769"}],
  "stocks":{"09465628":{"statusCode":"IN_STOCK","quantity":11,
                        "transitStatus":"NO_TRANSIT","backInStock":false,
                        "disableSizeChip":false,"transitLocalized":"",
                        "statusLocalized":"In stock","isDCStock":false}},
  "prices":{"09465628":{"base":{"currency":{"code":"GBP","symbol":"£"},"value":59.9},
                        "promo":null,"isDualPrice":false,"taxPolicy":"INCLUSIVE"}}}}
```

This single response supplies the **real colour × size matrix** (`l2s`), the
per-variant price (`prices[l2Id]`) and the per-variant stock (`stocks[l2Id]`).
No Cartesian product is ever generated: a variant row only exists when an `l2s`
entry exists.

Also verified: `GET …/products/{productId}?httpFailure=true` returns a product
object with the same `l2s` array (21,641 bytes for the UK example) — useful if
the catalogue item is not available. `GET …/taxonomies` and
`…/l2s/{l2Id}/stock` both return **404**, so they are not used.

### 3.3b PLD: several real variants share one colour + one size

Products such as trousers expose **multiple PLDs** (product length/design
variants). Example `E487608-000` (UK):

```text
l2 count: 84        duplicate (colour,size) combos: 28      pld distribution: {010: 28, 020: 28, 030: 28}

03 001 pld 010  l2Id 09560721  comm 489382-03-001-010  stock LOW_STOCK  qty 1
03 001 pld 020  l2Id 09560661  comm 487608-03-001-020  stock IN_STOCK   qty 11
03 001 pld 030  l2Id 09560781  comm 489383-03-001-030  stock IN_STOCK   qty 11
```

Three genuinely different SKUs (different `l2Id`, different `communicationCode`,
different stock) collapse onto one `{colour}|{size}` pair. A key built from
colour+size alone would silently lose two thirds of those variants and produce a
fake "stock changed" event on every run.

Rule implemented: `pld.displayCode` is appended to `variant_key` **only when the
product has more than one PLD** — single-PLD products keep the documented
four-part key `{region}|{product}|{colour}|{size}`, multi-PLD products get
`{region}|{product}|{colour}|{size}|{pld}` and fill the `pld_display_code`
column.

### 3.4 Field mapping used by `src/adapters/uniqlo_global.py`

| Our field | Source | Notes |
|---|---|---|
| `product_name` | `items[].name` | verbatim |
| `department` | `items[].genderName` | Women / Men / Kids / Baby |
| `category_path` | taxonomy ids used for the listing | `WOMEN > Tops > T-Shirts` |
| `product_url_key` | `items[].productId` | e.g. `E487518-000`; **not** a SKU |
| `primary_display_product_id` | `items[].productId` | single id observed per item |
| `color_name` / `color_display_code` | `l2s[].color.displayCode` + `items[].colors[].name` | `09`, `55` kept as strings |
| `size_label` / `size_display_code` | `l2s[].size.displayCode` + `items[].sizes[].name` | `003`, `130`, `Age7-8(130)` kept as strings |
| `official_sku` | `l2s[].l2Id` | variant level (L2) identifier from the API |
| `official_communication_code` | `l2s[].communicationCode` | e.g. `487518-09-001-000` |
| `price_current` | `prices[l2Id].promo.value ?? prices[l2Id].base.value` | numeric |
| `price_original` | `prices[l2Id].base.value` | numeric |
| `price_sale` | `prices[l2Id].promo.value` | `null` when no promo |
| `lowest_price_30d` | — | **never observed in the API** ⇒ always empty |
| `stock_status` | `stocks[l2Id].statusCode` + `quantity` | see §4 |
| `is_purchasable` | `stocks[l2Id].statusCode` + `l2s[].sales` | `null` when unknown |
| `main_image_url` | `items[].images.main[color].image` | not re-hosted |
| `variant_url` | product url + `?colorDisplayCode=&sizeDisplayCode=` | only for real l2 combos |

### 3.5 Price fields observed

* `prices[l2Id].base.value` is the normal selling price in the market currency
  (`GBP 59.9`, `AUD`, `USD`), `taxPolicy: "INCLUSIVE"` for UK/AU.
* `prices[l2Id].promo` was `null` on the first sample, but a full run found
  **4,829 of 18,410 variants with a non-null promo** (e.g. UK `Baggy Straight
  Jeans`: `base 39.9`, `promo 19.9` → `price_current 19.90`,
  `price_original 39.90`, `price_sale 19.90`, `discount_percent 50.13`). The
  promo object uses the same `{currency:{code,symbol}, value}` shape as `base`.
* No "30-day lowest price" field exists in this payload, so `lowest_price_30d`
  stays empty instead of being approximated from promo copy.

### 3.6 Stock values observed

`result.stocks[l2Id].statusCode` — observed values in the delivered run:
`IN_STOCK` (13,877 variants), `STOCK_OUT` (2,859) and `OUT_OF_STOCK` (0 in this
sample, mapped and unit-tested). `quantity` is the available online quantity
(`11` for a typical IN_STOCK variant, `0` for STOCK_OUT); `disableSizeChip` /
`statusLocalized` accompany the code.

Mapping (see `src/normalizer.py`):

| statusCode | quantity | our status |
|---|---|---|
| `IN_STOCK` | > `low_stock_quantity` (default 5) | `in_stock` |
| `IN_STOCK` | 1…`low_stock_quantity` | `low_stock` |
| `STOCK_OUT` / `OUT_OF_STOCK` / `SOLD_OUT` | any | `out_of_stock` |
| unknown code | > 0 / 0 | `in_stock` / `out_of_stock`, raw code kept in the note |
| absent | absent | `unknown` (never reported as available) |

---

## 4. Sitemaps

`GET https://www.uniqlo.com/uk/sitemap_gb-en.xml` → `200 application/xml`,
848,247 bytes, 4,912 `<loc>` entries, of which 2,231 are product URLs
(`/{market}/{lang}/products/E…/00`).

`GET https://www.uniqlo.com/uk/sitemap_gb-en_l3_hreflang.xml` → `200`,
1,607,036 bytes, 287 category URLs (`/uk/en/women/outerwear/down`, …).

`GET https://www.uniqlo.com/au/sitemap_AU_pdp.xml` → `200`, 77,152 bytes,
product URLs only (generated by Screaming Frog per the comment header).

Use in the project: the sitemaps are **not** the product source of truth (they
include discontinued items and carry no price/stock), but they are used to
confirm that a taxonomy node has an official public PLP URL. When the slug
derived from the taxonomy names matches an L3 sitemap URL, that URL becomes the
node's `listing_url`; otherwise the verified API listing URL is used.

---

## 5. China (uniqlo.cn) — **VERIFIED**, crawled under an explicit policy override

### 5.1 Policy situation

`https://www.uniqlo.cn/robots.txt` (271 bytes, `200 text/plain`) whitelists seven
search-engine bots and ends with:

```text
User-Agent: *
Disallow: /
```

The adapter honours that by default (market reported as `blocked_by_policy`).
Because the operator explicitly asked for CN data, `config/markets.yaml` now sets
`respect_robots: false` for CN only. That flag:

* is logged at WARNING on every run and recorded in `crawl_report.json` under
  `policy_overrides.robots_waived_origins`;
* keeps fetching `robots.txt` **for the record** (the report quotes what was
  overridden);
* still refuses to touch login, account, cart, payment or CAPTCHA surfaces.

**The CN rows in this dataset were obtained against the site's stated crawling
policy.** Check the site's terms of use before redistributing.

### 5.2 How the data was found

A plain HTTP client only ever receives a ~6 KB SPA shell, so the endpoints were
located by (a) scanning the public webpack bundles (`/build/desktop.*.bundle.js`,
`/build/{n}.{hash}.chunk.js`) and (b) capturing the real XHR traffic of a
category page and a PDP with a headless browser (Playwright), which is exactly
the developer-tools procedure the README asks for.

Bundle evidence for the host resolution:

```js
// desktop.*.bundle.js
t.cdnPath = function (e) { if (e) return c(e) ? e : "https://www.uniqlo.cn" + e; }
function p(e) { ... return "https://d.uniqlo.cn/p" + e }   // service(name)
```

### 5.3 Verified endpoints (all anonymous, no login, no token)

| Purpose | Request | Result |
|---|---|---|
| category tree | `GET https://www.uniqlo.cn/data/shop_classification_PC.json` | `200`, 25,405 B, 4 departments + 75 level-2 categories with `/c/{code}.html` links |
| catalogue pagination | `POST https://d.uniqlo.cn/p/hmall-sc-service/search/searchWithCategoryCodeAndConditions/zh_CN` | `200`, JSON; `resp[1]` = product cards, `resp[2]` = `{productSum, pageSize}`, `resp[3]` = breadcrumb, `resp[4]` = sibling categories |
| product + variant matrix | `GET https://www.uniqlo.cn/data/products/spu/zh_CN/{productCode}.json` | `200`, 37 KB for `u0000000067702`; `summary` (64 keys) + `rows[56]` |
| per-SKU stock | `POST https://d.uniqlo.cn/p/stock/stock/query/zh_CN` | `200`; `resp[0].expressSkuStocks{productId: qty}` (48 keys), plus `skuStocks`, `bplStocks`, `bplSitSkuStocks` (37), `transitSkuStocks`, `preorderSkuStocks`, `hasStock` |
| list price / lifecycle | `GET https://www.uniqlo.cn/data/products/prodInfo/zh_CN/{productCode}.json` | `200`, 909 B; `originPrice`, `minPrice`, `maxPrice`, `stock`, `hasStock`, `approval`, `inactive`, `colorList` |
| images / description | `GET https://www.uniqlo.cn/data/products/zh_CN/{productCode}.json` | `200`, 18 KB; `main1000`, `main561`, `colorList`, `materialDescription`, `feature`, **`rows` keyed by SKU with the picture paths** |
| stock thresholds | `GET https://www.uniqlo.cn/data/stocklevel.json` | `200`; `lowStock_moreThan: 1`, `highStock_moreThan: 51` |

Exact pagination request body (page size is **capped at 25** by the server, so
`pageSize: 100` still returns 25):

```json
{"url":"/c/2wouter.html",
 "pageInfo":{"page":1,"pageSize":25,"withSideBar":"N"},
 "belongTo":"pc","rank":"overall","priceRange":{"low":0,"high":0},
 "color":[],"size":[],"season":[],"material":[],"sex":[],
 "categoryFilter":{},"identity":[],"insiteDescription":"","exist":[],
 "categoryCode":"2wouter","searchFlag":false,"description":""}
```

`GET https://www.uniqlo.cn/sitemap.xml` → **404** (no sitemap for CN).

### 5.4 Field mapping (`src/adapters/uniqlo_cn.py`)

| Our field | Source | Notes |
|---|---|---|
| `product_name` | `spu.summary.name` (fallback `card.name4zhCN`) | Chinese, verbatim |
| `cn_product_code` | `spu.summary.productCode` / card `productCode` | `u0000000067702` — style-level code, used in `variant_key` |
| `category_path` | discovered node path | e.g. `女装 > 外套` |
| `department` | `summary.sex` (`男装/男女同款`) | 男装→Men, 女装→Women, 童装→Kids, 婴幼儿装→Baby, 男女同款→Unisex |
| color code | `spu.rows[].colorNo` (`COL09`) | stored as `09`; `styleText` (`484610/09黑色`) is the authoritative display code |
| color name | `spu.rows[].style` | e.g. `黑色` |
| size label / code | `spu.rows[].sizeText` + `sizeNo` (`SMA002`) | stored as `002`; kids size codes (`KAG110`) become `110` |
| `official_sku` | `spu.rows[].omsSkuCode` | variant-level official code, e.g. `48751731002000` |
| `official_l2_id` | `spu.rows[].skuId` | numeric SKU id |
| `cn_variant_code` | mirrored from `official_l2_id` | CN-only column so every row carries a variant-level, searchable code; `cn_product_code` keeps the style-level URL code |
| `official_communication_code` | `spu.rows[].productId` | e.g. `u0000000067702000` |
| `price_current` | `spu.rows[].varyPrice` | CNY, per variant |
| `price_original` | `spu.summary.originPrice` | list/tag price |
| `price_sale` | `varyPrice` when below `originPrice` | time-limited / member offers stay separate from the base price |
| `stock_status` / `stock_quantity` | `stock/query` → `expressSkuStocks` > `skuStocks` > `realBplStock` > `bplStocks` > `bplSitSkuStocks` | `0` → `out_of_stock`, `1…low_stock_quantity` → `low_stock`, else `in_stock`; a variant missing from every map stays `unknown` |
| `variant_url` | — | **empty**: the CN page exposes no verified colour/size preselection parameters, so none is invented |

Observed variant matrix for `u0000000067702`: `rows` = 56 entries (8 sizes
`XS…4XL` × 6 colour/style entries), each with its own `omsSkuCode`/`skuId`.
`productCode` turned out to be **style level** (56 variants share one
`productCode`), which is why `variant_key` adds the colour and size codes.

Crawl scale observed in the delivered run: 4 departments, 75 level-2 categories,
**1,816 unique products** discovered across 215 category-search pages, 500 parsed
(13,746 variants). Per-variant stock came back for ~84% of variants; the rest are
reported `unknown` rather than assumed in stock.

### 5.5 One product, several styles: the colour number inside `styleText` repeats

A CN product can group several *styles*. Example `u0000000067702`:

```text
colorList: [{"styleText":"484610/09黑色","colorNo":"COL09"},
            {"styleText":"484610/32深米色","colorNo":"COL32"},
            {"styleText":"487318/09黑色","colorNo":"COL99"},   <-- style 487318, colour 09
            {"styleText":"487318/32深米色","colorNo":"COL98"}, ...]
```

Taking the number out of `styleText` (`09`) as the colour display code makes
`COL09` and `COL99` collapse into the same display code, and therefore into the
same `variant_key` for every size. That produced duplicated keys, lost variants
and a fake price/stock change on every run.

Rule implemented: the CN colour display code is the colour's **own** code
(`COL09 → 09`, `COL99 → 99`); the style prefix stays available in `styleText`
for auditing. Any residual duplicate colour/size pair inside one product is
skipped with a note instead of overwriting.

---

## 6. Still unverified / known gaps

1. **CN category depth**: only level 2 (`部门 > 大类`) is walked. Level 3
   (`searchCategoryInfo`) exists and was observed, but expanding it multiplies
   request count; the CN L2 page already lists the products for its subtree.
2. **CN promo semantics**: `varyPrice` vs `originPrice` is used for the discount;
   the separate member-price / coupon stack
   (`hmall-promotion-service` option APIs) is **not** collected, so
   `discount_percent` reflects only the list-price gap.
3. **CN per-SKU stock completeness**: the stock service returns several maps
   with different coverage (express 48/48, bplSit 37/48 for the sampled product);
   a variant absent from every map is reported `unknown`, never `in_stock`.
4. **Cartesian completeness**: for a few products the API's `l2s` array is
   smaller than `colors × sizes`; that is treated as authoritative (those
   combinations genuinely do not exist), not as missing data.
5. **Listing completeness**: offset paging drift on the global sites (UK 1389
   unique of a reported 1447, ≈96%; AU 1278, US 1269); recorded per market in
   `crawl_report.json`. The gap is **not** filled by enumerating guessed ids.
6. **Detail coverage of this delivery**: the delivered run caps detail parsing at
   500 products per market (`--max-products 500`). Discovery and pagination are
   complete; only the per-product detail calls are capped.
7. **Category depth (global)**: the default run walks `gender → class` (depth 2)
   because each extra level multiplies listing requests; `--category-depth 3`
   produces `gender > class > category` paths at a much higher request cost.
8. **Category links**: a taxonomy node's `listing_url` is the official PLP URL
   only when its derived slug matches an entry in the market's L3 sitemap;
   otherwise the verified API listing URL is stored (10,280 of 18,410 records got
   an official PLP URL).
7. **Tarpitting**: the CDN occasionally trickles a response; requests are capped
   at `max_request_seconds` (45 s) and a run aborts a market after
   `market_failure_threshold` consecutive refusals instead of retrying forever.
