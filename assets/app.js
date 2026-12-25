/* ==========================================================================
 * UNIQLO 四地区商品档案目录 — 前端加载与检索逻辑
 * --------------------------------------------------------------------------
 * 数据全部外置：先读 manifest，再按需读取 summary / taxonomy / 市场索引 /
 * 记录分区。任何商品记录都不写死在 HTML 或本脚本里。
 * 同一个文件在一次会话中只请求一次，结果缓存在内存中。
 * ========================================================================== */
(function () {
  'use strict';

  var FETCH_TIMEOUT_MS = 20000;
  //: 搜索索引 / 记录分区动辄几十 MB，部署到公网后 20 秒不够，单独给一个更宽的上限
  var DATA_TIMEOUT_MS = 120000;
  //: 商品目录默认每页 20 条，用户可在分页栏里改（0 = 全部）
  var DEFAULT_PAGE_SIZE = 10;
  var SEARCH_DEBOUNCE_MS = 180;

  /* 允许部署方通过 window.UNIQLO_WEB_CONFIG 覆盖数据根路径（例如 CDN）。 */
  var OVERRIDES = window.UNIQLO_WEB_CONFIG || {};

  var STOCK_LABELS = {
    in_stock: '有货',
    low_stock: '少量',
    out_of_stock: '缺货',
    preorder: '预售',
    not_listed: '未上架',
    unknown: '未知'
  };

  //: 越靠前越"可买"，用于给合并后的商品挑默认 sku
  var STOCK_RANK = {
    in_stock: 0, low_stock: 1, preorder: 2, out_of_stock: 3, not_listed: 4, unknown: 5
  };

  var state = {
    manifest: null,
    summary: null,
    taxonomy: null,
    thumbs: {},
    dataBase: './data/',
    indices: new Map(),      // region -> entries[]
    indexPromises: new Map(),
    partitions: new Map(),   // path -> records[]
    partitionPromises: new Map(),
    records: [],             // 当前筛选后的结果
    groups: [],              // 按商品合并后的结果
    items: [],               // 当前分页实际使用的列表（groups 或 records）
    page: 0,
    pageSize: DEFAULT_PAGE_SIZE,
    categoryQuery: '',
    activeTaxonomyRegion: '',
    collapsed: new Set(),
    failedRegions: {},       // 索引加载失败的市场，下次筛选时强制重试
    ready: false
  };

  /* -------------------------------------------------------------- DOM utils */
  function $(id) { return document.getElementById(id); }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    return node;
  }

  function setStatus(node, type, message, retry) {
    if (!node) { return; }
    node.hidden = false;
    node.className = 'status status--' + type;
    var spinner = node.querySelector('.status__spinner');
    if (!spinner && type === 'loading') {
      spinner = el('span', 'status__spinner');
      spinner.setAttribute('aria-hidden', 'true');
      node.insertBefore(spinner, node.firstChild);
    }
    if (spinner && type !== 'loading') { spinner.remove(); }
    var text = node.querySelector('.status__text');
    if (!text) {
      text = el('span', 'status__text');
      node.appendChild(text);
    }
    text.textContent = message;
    var button = node.querySelector('.status__retry');
    if (button) {
      button.hidden = !retry;
      button.onclick = retry || null;
    }
  }

  function hideStatus(node) { if (node) { node.hidden = true; } }

  function formatNumber(value) {
    if (value === null || value === undefined || value === '') { return '—'; }
    var num = Number(value);
    if (!isFinite(num)) { return String(value); }
    return num.toLocaleString('en-US');
  }

  function formatPrice(value, currency) {
    if (value === null || value === undefined || value === '') { return '未提供'; }
    var num = Number(value);
    if (!isFinite(num)) { return '未提供'; }
    return (currency ? currency + ' ' : '') + num.toFixed(2);
  }

  function formatPercent(value) {
    if (value === null || value === undefined) { return '—'; }
    var num = Number(value);
    if (!isFinite(num)) { return '—'; }
    return (num * 100).toFixed(1) + '%';
  }

  function formatTimestamp(value) {
    if (!value) { return '—'; }
    return String(value).replace('T', ' ').replace('Z', ' UTC');
  }

  function textOrUnknown(value) {
    if (value === null || value === undefined || value === '') { return '未提供'; }
    return String(value);
  }

  /* ------------------------------------------------------------- data fetch */
  /**
   * 便携版（portable）说明：
   * 浏览器禁止 file:// 页面用 fetch() 读取同级 JSON，但允许加载 <script>。
   * 便携版把每个 data/*.json 转成同名的 *.js（写入 window.__UQ_DATA 注册表），
   * 本脚本在 portable 模式下改用动态 <script> 按需加载，因此双击 index.html 即可使用。
   */
  var PORTABLE = Boolean(OVERRIDES.portable) ||
    (typeof location !== 'undefined' && location.protocol === 'file:');
  var DATA_REGISTRY = window.__UQ_DATA || (window.__UQ_DATA = {});

  function joinUrl(base, path) {
    if (/^https?:\/\//i.test(path)) { return path; }
    var cleanBase = base.endsWith('/') ? base : base + '/';
    return cleanBase + path.replace(/^\.?\//, '');
  }

  function fetchJson(url, label, timeoutMs) {
    var limit = timeoutMs || FETCH_TIMEOUT_MS;
    var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = setTimeout(function () { if (controller) { controller.abort(); } }, limit);
    var options = { cache: 'no-cache', headers: { Accept: 'application/json' } };
    if (controller) { options.signal = controller.signal; }
    return fetch(url, options)
      .then(function (response) {
        if (!response.ok) {
          throw new Error((label || url) + ' HTTP ' + response.status);
        }
        return response.json();
      })
      .catch(function (error) {
        if (error && error.name === 'AbortError') {
          throw new Error((label || url) + ' 请求超时');
        }
        throw error;
      })
      .finally(function () { clearTimeout(timer); });
  }

  function dataScriptUrl(path) {
    var relative = String(path).replace(/\.json$/i, '') + '.js';
    return joinUrl(state.dataBase, relative);
  }

  function loadScriptData(path, label) {
    if (Object.prototype.hasOwnProperty.call(DATA_REGISTRY, path)) {
      return Promise.resolve(DATA_REGISTRY[path]);
    }
    var url = dataScriptUrl(path);
    return new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = url;
      script.async = true;
      script.onload = function () {
        script.remove();
        if (Object.prototype.hasOwnProperty.call(DATA_REGISTRY, path)) {
          resolve(DATA_REGISTRY[path]);
        } else {
          reject(new Error((label || path) + ' 未写入数据注册表：' + url));
        }
      };
      script.onerror = function () {
        script.remove();
        reject(new Error((label || path) + ' 加载失败（便携版数据文件缺失）：' + url));
      };
      document.head.appendChild(script);
    });
  }

  function loadData(path, label, timeoutMs) {
    if (PORTABLE) { return loadScriptData(path, label); }
    return fetchJson(joinUrl(state.dataBase, path), label, timeoutMs);
  }

  function loadManifest() {
    if (PORTABLE) {
      return loadScriptData('manifest.json', 'manifest.json').then(function (manifest) {
        return acceptManifest(manifest);
      });
    }
    var manifestUrl = OVERRIDES.manifest_url || './data/manifest.json';
    return fetchJson(manifestUrl, 'manifest.json').then(acceptManifest);
  }

  function acceptManifest(manifest) {
    if (!manifest || manifest.total_records === undefined) {
      throw new Error('manifest.json 缺少必要字段');
    }
    if (manifest.schema_version !== 1) {
      throw new Error('不支持的数据版本 schema_version=' + manifest.schema_version);
    }
    state.manifest = manifest;
    state.dataBase = OVERRIDES.data_base_url || manifest.data_base_url || './data/';
    return manifest;
  }

  function loadSummary() {
    return loadData('summary.json', 'summary.json').then(function (summary) {
      state.summary = summary;
      return summary;
    });
  }

  function loadTaxonomy() {
    return loadData('taxonomy.json', 'taxonomy.json').then(function (taxonomy) {
      state.taxonomy = taxonomy;
      return taxonomy;
    });
  }

  function loadThumbnails() {
    // 缩略图清单很小（每个商品一条），随总览一起加载；图片本身按需懒加载
    return loadData('thumbnails.json', '商品缩略图清单')
      .then(function (map) {
        state.thumbs = map || {};
        return state.thumbs;
      })
      .catch(function () {
        state.thumbs = {};
        return {};
      });
  }

  function thumbnailFor(entry) {
    var key = (entry.region_code || '') + '|' +
      (entry.product_url_key || entry.cn_product_code || '');
    var info = state.thumbs[key];
    if (!info) { return ''; }
    if (info.local) { return './' + info.local; }
    return info.url || '';
  }

  function loadRegionIndex(region) {
    if (!region) { return Promise.resolve([]); }
    if (state.indices.has(region)) { return Promise.resolve(state.indices.get(region)); }
    if (state.indexPromises.has(region)) { return state.indexPromises.get(region); }
    var meta = (state.manifest.search_index || []).filter(function (item) {
      return item.region_code === region;
    })[0];
    // a large market index may be sharded so no single file exceeds the host limit
    var parts = (meta && meta.parts && meta.parts.length)
      ? meta.parts
      : [meta ? meta.path : 'search-index/' + region + '.json'];
    var expected = meta && typeof meta.record_count === 'number' ? meta.record_count : null;
    var promise = parts.reduce(function (chain, part) {
      return chain.then(function (acc) {
        return loadData(part, '搜索索引 ' + region, DATA_TIMEOUT_MS).then(function (entries) {
          return acc.concat(Array.isArray(entries) ? entries : []);
        });
      });
    }, Promise.resolve([]))
      .then(function (list) {
        // 下载被截断时宁可报错重试，也不要把空索引缓存下来（否则之后永远查不到）
        if (expected && list.length === 0) {
          throw new Error('搜索索引 ' + region + ' 返回空数据（预期 ' + expected + ' 条）');
        }
        state.indices.set(region, list);
        delete state.failedRegions[region];
        state.indexPromises.delete(region);
        return list;
      })
      .catch(function (error) {
        state.indexPromises.delete(region);
        throw error;
      });
    state.indexPromises.set(region, promise);
    return promise;
  }

  function ensureIndices(retryFailed) {
    var selected = $('filter-market').value;
    var regions = selected
      ? [selected]
      : ((state.manifest && state.manifest.markets) || []).map(function (market) {
        return market.code;
      });
    return Promise.all(regions.map(function (region) {
      // 只重试失败的（或被强制的）市场，已经加载好的不要重新下载几十 MB
      if (retryFailed && (state.failedRegions[region] || !state.indices.has(region))) {
        state.indices.delete(region);
        state.indexPromises.delete(region);
      }
      return loadRegionIndex(region).catch(function (error) {
        // 单个市场索引缺失不应阻断其他市场；但绝不能把失败当成"空索引"缓存，
        // 否则后续再点分类/切市场都会拿到空数组，页面永远没有结果
        console.warn(error);
        state.indices.delete(region);
        state.failedRegions[region] = String((error && error.message) || error);
        return [];
      });
    }));
  }

  function loadPartition(path) {
    if (!path) { return Promise.reject(new Error('记录缺少分区路径')); }
    if (state.partitions.has(path)) { return Promise.resolve(state.partitions.get(path)); }
    if (state.partitionPromises.has(path)) { return state.partitionPromises.get(path); }
    var promise = loadData(path, '记录分区 ' + path, DATA_TIMEOUT_MS)
      .then(function (records) {
        var list = Array.isArray(records) ? records : [];
        state.partitions.set(path, list);
        state.partitionPromises.delete(path);
        return list;
      })
      .catch(function (error) {
        state.partitionPromises.delete(path);
        throw error;
      });
    state.partitionPromises.set(path, promise);
    return promise;
  }

  /* --------------------------------------------------------------- bootstrap */
  function bootstrap() {
    setStatus($('global-status'), 'loading', '正在加载数据清单 manifest…');
    loadManifest()
      .then(function (manifest) {
        setStatus($('global-status'), 'loading', '正在加载总览与分类体系…');
        return Promise.all([loadSummary(), loadTaxonomy(), loadThumbnails()])
          .then(function () { return manifest; });
      })
      .then(function (manifest) {
        state.ready = true;
        hideStatus($('global-status'));
        var portableNote = $('portable-note');
        if (portableNote && PORTABLE) { portableNote.hidden = false; }
        renderMasthead(manifest);
        renderFacts();
        renderOverview();
        renderTaxonomyForMarket(readFilters().market);
        setStatus($('global-status'), 'loading', '正在加载搜索索引…');
        // 走统一的加载入口：失败不会被缓存成空索引，并给出可重试的错误提示
        return refreshIndicesThenFilter(true);
      })
      .catch(function (error) {
        console.error(error);
        setStatus($('global-status'), 'error', '数据文件加载失败：' + error.message, bootstrap);
        var summary = $('results-summary');
        if (summary) { summary.textContent = '数据加载失败，请点击上方“重试”。'; }
      });
  }

  /* ----------------------------------------------------------------- render */
  function renderMasthead(manifest) {
    // 页头已精简为只剩「下载 Excel」，其余统计信息在 02 档案总览里
    var footer = $('footer-generated');
    if (footer) { footer.textContent = formatTimestamp(manifest.generated_at); }
    if (manifest.downloads && manifest.downloads.workbook) {
      $('download-workbook').setAttribute('href', './' + manifest.downloads.workbook);
      $('download-workbook').hidden = false;
    } else {
      // hosted without the workbook (e.g. host caps a file at 25 MiB)
      var download = $('download-workbook');
      if (download) { download.hidden = true; }
    }

    var select = $('filter-market');
    while (select.options.length > 1) { select.remove(1); }
    (manifest.markets || []).forEach(function (market) {
      var option = el('option', null, market.code + ' · ' + market.name);
      option.value = market.code;
      select.appendChild(option);
    });
    renderMarketRadios();
  }

  function renderFacts() {
    var warnings = (state.summary && state.summary.completeness_warnings) || [];
    var box = $('completeness');
    var list = $('completeness-list');
    list.textContent = '';
    if (!warnings.length) { box.hidden = true; return; }
    warnings.forEach(function (warning) { list.appendChild(el('li', null, warning)); });
    box.hidden = false;
  }

  function card(label, value, note) {
    var wrap = el('div', 'card');
    wrap.appendChild(el('p', 'card__label', label));
    wrap.appendChild(el('p', 'card__value', value));
    if (note) { wrap.appendChild(el('p', 'card__note', note)); }
    return wrap;
  }

  function renderOverview() {
    var summary = state.summary || {};
    var totals = summary.totals || {};
    var cards = $('overview-cards');
    cards.textContent = '';
    cards.appendChild(card('变体记录', formatNumber(totals.variants), '市场 × 商品 × 颜色 × 尺码'));
    cards.appendChild(card('商品款式', formatNumber(totals.products), '按市场内商品代码去重'));
    cards.appendChild(card('价格覆盖率', formatPercent(totals.price_coverage), '有明确价格的变体占比'));
    cards.appendChild(card('市场数', formatNumber((summary.markets || []).length), '本期覆盖 UK / AU / US / CN'));

    var tbody = $('market-table-body');
    tbody.textContent = '';
    (summary.markets || []).forEach(function (market) {
      var tr = el('tr');
      tr.appendChild(el('td', null, market.code + ' · ' + market.name));
      var statusCell = el('td');
      var badge = el('span', 'tag', market.status || 'unknown');
      if (market.status === 'ok') { badge.classList.add('tag--market'); }
      statusCell.appendChild(badge);
      tr.appendChild(statusCell);
      tr.appendChild(el('td', null, market.currency_code || '—'));
      var variants = el('td', 'num', formatNumber(market.variants));
      tr.appendChild(variants);
      tr.appendChild(el('td', 'num', formatNumber(market.products_discovered)));
      tr.appendChild(el('td', 'num', formatPercent(market.price_coverage)));
      tr.appendChild(el('td', 'num', formatPercent(market.stock_coverage)));
      var note = el('td', 'muted', (market.notes && market.notes[0]) || market.robots_note || '—');
      tr.appendChild(note);
      tbody.appendChild(tr);
    });

    renderBarList($('stock-distribution'), summary.by_stock_status || {}, function (key) {
      return (STOCK_LABELS[key] || key) + ' (' + key + ')';
    });
    renderBarList($('department-distribution'), summary.by_department || {}, function (key) {
      return key;
    });
    var departments = Object.keys(summary.by_department || {});
    var deptSelect = $('filter-department');
    while (deptSelect.options.length > 1) { deptSelect.remove(1); }
    departments.forEach(function (name) {
      var option = el('option', null, name);
      option.value = name;
      deptSelect.appendChild(option);
    });
  }

  function renderBarList(node, data, labeler) {
    node.textContent = '';
    var entries = Object.keys(data).map(function (key) { return [key, data[key]]; });
    if (!entries.length) { node.appendChild(el('li', 'muted', '暂无数据')); return; }
    entries.sort(function (a, b) { return b[1] - a[1]; });
    var max = entries[0][1] || 1;
    entries.slice(0, 8).forEach(function (pair) {
      var li = el('li');
      li.appendChild(el('span', null, labeler(pair[0])));
      var bar = el('span', 'bar');
      var fill = el('span');
      fill.style.width = Math.max(2, Math.round((pair[1] / max) * 100)) + '%';
      bar.appendChild(fill);
      li.appendChild(bar);
      li.appendChild(el('span', 'value', formatNumber(pair[1])));
      node.appendChild(li);
    });
  }

  /**
   * 分类体系跟随「筛选 · 市场」：不再单独放地区标签页（与市场单选重复）。
   * 全部市场时展示第一个地区的树，并在标题下注明。
   */
  function taxonomyRegionFor(market) {
    var regions = (state.taxonomy && state.taxonomy.regions) || [];
    if (!regions.length) { return null; }
    if (market) {
      var hit = regions.filter(function (item) { return item.code === market; })[0];
      if (hit) { return hit; }
    }
    return regions[0];
  }

  function renderTaxonomyForMarket(market) {
    var region = taxonomyRegionFor(market);
    var caption = $('taxonomy-region');
    if (!region) {
      $('taxonomy-tree').textContent = '暂无分类数据。';
      if (caption) { caption.textContent = ''; }
      return;
    }
    if (caption) {
      caption.textContent = market && region.code === market
        ? region.code + ' · ' + region.name
        : '全部市场 · 默认展示 ' + region.code + ' · ' + region.name;
    }
    renderTaxonomy(region.code);
  }

  function renderTaxonomy(regionCode) {
    if (!regionCode) {
      $('taxonomy-tree').textContent = '暂无分类数据。';
      return;
    }
    state.activeTaxonomyRegion = regionCode;
    var region = ((state.taxonomy && state.taxonomy.regions) || []).filter(function (item) {
      return item.code === regionCode;
    })[0];
    var host = $('taxonomy-tree');
    host.textContent = '';
    if (!region || !region.nodes || !region.nodes.length) {
      host.appendChild(el('p', 'muted', '该市场暂无已确认的分类节点。'));
      return;
    }
    host.appendChild(buildTree(region.nodes, 0));
  }

  function buildTree(nodes, depth, ancestors) {
    var root = el('ul');
    ancestors = ancestors || [];
    if (depth === 0) { root.setAttribute('role', 'tree'); }
    nodes.forEach(function (node) {
      var li = el('li');
      li.setAttribute('role', 'treeitem');
      var row = el('div', 'tree__row');
      var kids = node.children || [];
      var toggle = el('button', 'tree__toggle', kids.length ? '−' : '+');
      toggle.type = 'button';
      toggle.disabled = !kids.length;
      row.appendChild(toggle);
      var label = el('button', 'tree__label', node.name);
      label.type = 'button';
      label.title = '在目录中筛选该分类';
      label.addEventListener('click', function () {
        filterByCategoryChain(ancestors.concat([node]));
        // 移动端选完分类就把抽屉收起来，直接看结果
        sidebar.close();
        document.getElementById('catalogue').scrollIntoView({ behavior: 'smooth', block: 'start' });
      });
      row.appendChild(label);
      row.appendChild(el('span', 'tree__level', 'L' + (node.level || depth + 1)));
      row.appendChild(el('span', 'tree__count', formatNumber(node.record_count) + ' 件'));
      if (node.listing_url) {
        var link = el('a', 'tree__external', '官网分类页 ↗');
        link.href = node.listing_url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        row.appendChild(link);
      }
      li.appendChild(row);
      if (kids.length) {
        // 大类（L1）默认收起，更深的层级默认展开
        var collapsed = depth === 0;
        var child = buildTree(kids, depth + 1, ancestors.concat([node]));
        child.hidden = collapsed;
        li.appendChild(child);
        toggle.textContent = collapsed ? '+' : '−';
        toggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        toggle.addEventListener('click', function () {
          var opened = child.hidden;
          child.hidden = !opened;
          toggle.textContent = opened ? '−' : '+';
          toggle.setAttribute('aria-expanded', opened ? 'true' : 'false');
        });
      }
      root.appendChild(li);
    });
    return root;
  }

  /* ---------------------------------------------------------------- filters */
  /** 一条变体属于哪个色系（结果缓存到记录上）。 */
  function familyKeyOf(entry) {
    if (entry.__family) { return entry.__family; }
    var family = colorFamily(entry.color_name || '', entry.color_display_code || '');
    try { entry.__family = family.key; } catch (error) { /* ignore */ }
    return family.key;
  }

  function readFilters() {
    var term = ($('filter-q').value || '').trim().toLowerCase();
    return {
      // 一个输入框同时匹配商品名和商品代码
      q: term,
      code: term,
      market: $('filter-market').value,
      department: $('filter-department').value,
      stock: $('filter-stock').value,
      families: chosenFamilies(),
      size: $('filter-size').value,
      category: ($('filter-category').value || '').trim().toLowerCase(),
      priceMin: parseFloat($('filter-price-min').value),
      priceMax: parseFloat($('filter-price-max').value),
      sort: $('filter-sort').value,
      grouped: $('group-products') ? $('group-products').checked : true
    };
  }

  /** 商品名（小写），关键词只在这一列里匹配。 */
  function nameOf(entry) {
    if (entry.__name !== undefined) { return entry.__name; }
    var text = String(entry.product_name || '').toLowerCase();
    try { entry.__name = text; } catch (error) { /* frozen object: ignore */ }
    return text;
  }

  /** 各类代码字段，供「代码」输入框精确定位。 */
  function codesOf(entry) {
    if (entry.__codes) { return entry.__codes; }
    var raw = [
      entry.cn_product_code, entry.cn_variant_code, entry.official_sku,
      entry.official_l2_id, entry.product_url_key
    ].map(function (value) {
      return String(value || '').trim().toLowerCase();
    }).filter(Boolean);
    var list = raw.slice();
    // 卡片上显示的是 6 位 ID（E484164-000 -> 484164），代码检索也要能用它命中
    raw.forEach(function (code) {
      var official = code.match(/^[e](\d{6})/);
      if (official && list.indexOf(official[1]) === -1) { list.push(official[1]); }
      var cn = code.match(/^u0*(\d+)$/);
      if (cn && list.indexOf(cn[1]) === -1) { list.push(cn[1]); }
    });
    try { entry.__codes = list; } catch (error) { /* frozen object: ignore */ }
    return list;
  }

  function matches(entry, filters) {
    if (filters.market && entry.region_code !== filters.market) { return false; }
    if (filters.department && entry.department !== filters.department) { return false; }
    if (filters.stock && (entry.stock_status || 'unknown') !== filters.stock) { return false; }
    if (filters.families && filters.families.length &&
        filters.families.indexOf(familyKeyOf(entry)) === -1) { return false; }
    if (filters.size && (entry.size_display_code || '') !== filters.size) { return false; }
    if (filters.category) {
      if (!categoryMatches(entry, filters.category)) { return false; }
    }
    if (!isNaN(filters.priceMin) || !isNaN(filters.priceMax)) {
      var price = entry.price_current;
      if (price === null || price === undefined) { return false; }
      if (!isNaN(filters.priceMin) && Number(price) < filters.priceMin) { return false; }
      if (!isNaN(filters.priceMax) && Number(price) > filters.priceMax) { return false; }
    }
    if (filters.q) {
      // 同一个输入框：命中商品名（多词 AND）或命中代码，任一即可
      var name = nameOf(entry);
      var terms = filters.q.split(/\s+/).filter(Boolean);
      var nameHit = true;
      for (var i = 0; i < terms.length; i += 1) {
        if (name.indexOf(terms[i]) === -1) { nameHit = false; break; }
      }
      if (!nameHit) {
        var codes = codesOf(entry);
        var codeHit = false;
        for (var j = 0; j < codes.length; j += 1) {
          if (codes[j] === filters.q ||
              (filters.q.length >= 3 && codes[j].indexOf(filters.q) === 0)) {
            codeHit = true;
            break;
          }
        }
        if (!codeHit) { return false; }
      }
    }
    return true;
  }

  function sortRecords(records, filters) {
    var copy = records.slice();
    var singleMarket = Boolean(filters.market);
    switch (filters.sort) {
      case 'name':
        copy.sort(function (a, b) {
          return String(a.product_name || '').localeCompare(String(b.product_name || ''), 'en');
        });
        break;
      case 'price_asc':
        if (!singleMarket) { return copy; }
        copy.sort(function (a, b) { return numOr(a.price_current, Infinity) - numOr(b.price_current, Infinity); });
        break;
      case 'price_desc':
        if (!singleMarket) { return copy; }
        copy.sort(function (a, b) { return numOr(b.price_current, -Infinity) - numOr(a.price_current, -Infinity); });
        break;
      case 'captured_desc':
        copy.sort(function (a, b) {
          return String(b.captured_at_utc || '').localeCompare(String(a.captured_at_utc || ''));
        });
        break;
      case 'stock':
        copy.sort(function (a, b) {
          return String(a.stock_status || '').localeCompare(String(b.stock_status || ''));
        });
        break;
      default:
        break;
    }
    return copy;
  }

  function numOr(value, fallback) {
    var num = Number(value);
    return isFinite(num) ? num : fallback;
  }

  /* --------------------------------------------------- category path matching */
  function splitPaths(entry) {
    var raw = entry.category_paths || entry.category_path || '';
    var list = String(raw).split('|').map(function (part) { return part.trim(); })
      .filter(Boolean);
    if (entry.category_path && list.indexOf(String(entry.category_path).trim()) === -1) {
      list.unshift(String(entry.category_path).trim());
    }
    return list;
  }

  function pathSegments(path) {
    return String(path || '').split('>').map(function (part) {
      return part.trim().toLowerCase();
    }).filter(Boolean);
  }

  /**
   * 「男装 > 内衣 · 内裤 · 袜子」这类查询必须按**整条路径**匹配。
   * 只比对叶子名会把其它部门下同名分类的商品一起捞出来
   * （例如女装 > 内衣 · 内裤 · 袜子）。
   * 不带 ">" 的输入仍然是宽松的子串匹配，便于自由检索。
   */
  function categoryMatches(entry, query) {
    var q = String(query || '').trim().toLowerCase();
    if (!q) { return true; }
    var paths = splitPaths(entry);
    if (!paths.length) { return false; }
    if (q.indexOf('>') === -1) {
      for (var i = 0; i < paths.length; i += 1) {
        if (paths[i].toLowerCase().indexOf(q) !== -1) { return true; }
      }
      var primary = String(entry.category_path || '').toLowerCase();
      return primary.indexOf(q) !== -1;
    }
    return Boolean(matchedCategoryPath(entry, q));
  }

  /** 返回该记录里与查询匹配的那条完整分类路径（用于结果展示）。 */
  function matchedCategoryPath(entry, query) {
    var q = String(query || '').trim().toLowerCase();
    var paths = splitPaths(entry);
    if (!q) { return ''; }
    if (q.indexOf('>') === -1) {
      for (var i = 0; i < paths.length; i += 1) {
        if (paths[i].toLowerCase().indexOf(q) !== -1) { return paths[i]; }
      }
      return '';
    }
    var wanted = pathSegments(q);
    for (var p = 0; p < paths.length; p += 1) {
      var segments = pathSegments(paths[p]);
      for (var start = 0; start + wanted.length <= segments.length; start += 1) {
        var hit = true;
        for (var j = 0; j < wanted.length; j += 1) {
          if (segments[start + j] !== wanted[j]) { hit = false; break; }
        }
        if (hit) { return paths[p]; }
      }
    }
    return '';
  }

  /**
   * 加载（或补载）搜索索引，然后按当前筛选渲染。
   *
   * 返回 Promise<boolean>：true 表示索引可用并已渲染；false 表示确实没有可用索引
   * （此时页面顶部会显示带“重试”的错误条）。
   *
   * 关键点：慢网络下用户可能在索引还没到时就点了分类，这里必须等索引真正就绪再渲染；
   * 加载失败的市场不会被记住成“空索引”，下次筛选会自动重试。
   */
  function refreshIndicesThenFilter(force) {
    var filters = readFilters();
    var regions = filters.market
      ? [filters.market]
      : ((state.manifest && state.manifest.markets) || []).map(function (market) {
        return market.code;
      });
    var retry = Boolean(force) || regions.some(function (region) {
      return Boolean(state.failedRegions[region]);
    });
    setStatus($('global-status'), 'loading', '正在加载搜索索引…');
    return ensureIndices(retry).then(function () {
      // 索引加载期间用户可能改了筛选/排序：这里必须重新读一次，不能用开始时的快照，
      // 否则会把后改的排序覆盖回旧值
      var current = readFilters();
      if (current.market) {
        regions = [current.market];
      }
      var failed = regions.filter(function (region) { return state.failedRegions[region]; });
      var usable = regions.filter(function (region) { return state.indices.has(region); });
      if (failed.length && !usable.length) {
        var first = failed[0];
        setStatus($('global-status'), 'error',
          '搜索索引加载失败（' + first + '）：' + state.failedRegions[first],
          function () { refreshIndicesThenFilter(true); });
        $('results-summary').textContent = '搜索索引未加载，请点击上方“重试”。';
        return false;
      }
      if (failed.length) {
        // 部分市场失败：先渲染已加载的市场，同时保留可重试的提示
        setStatus($('global-status'), 'error',
          failed.join(' / ') + ' 的搜索索引加载失败，已显示其它市场；点此重试',
          function () { refreshIndicesThenFilter(true); });
      } else {
        hideStatus($('global-status'));
      }
      applyFilters();
      return true;
    });
  }

  /**
   * 分类树的点击筛选。
   *
   * 有些分类页的名字不会出现在任何商品的 category_path 里：
   *   · 站点会为「系列 / 合集」单开一页（例如 CN 的 T恤·卫衣·摇粒绒系列），
   *     商品只记在最具体的那个分类下；
   *   · 只走到 L2 的采集不会产生 L3 路径。
   * 此时直接按该名字筛选会得到 0 条，所以逐级回退到最近一个有结果的上级分类，
   * 并明确告诉用户"显示的是上级分类"。
   */
  function filterByCategoryChain(chain) {
    var index = chain.length - 1;
    function chainPath(upto) {
      // 用整条路径（含部门）作为筛选条件，避免"男装-内衣"命中"女装-内衣"
      return chain.slice(0, upto + 1).map(function (node) { return node.name; }).join(' > ');
    }
    function attempt() {
      var node = chain[index];
      $('filter-category').value = chainPath(index);
      setMarket(state.activeTaxonomyRegion);
      return refreshIndicesThenFilter().then(function (ok) {
        if (!ok) {
          // 索引没加载成功：不要退化成"该分类没有商品"，也不要把上级分类一路试下去
          setCategoryNote('搜索索引尚未加载成功，暂时无法按分类筛选；请点击顶部“重试”。');
          return;
        }
        if (state.records.length > 0 || index === 0) {
          var fellBack = index !== chain.length - 1;
          setCategoryNote(fellBack
            ? '「' + chainPath(chain.length - 1) + '」没有独立商品记录，已显示上级分类「' +
              chainPath(index) + '」的结果。'
            : '');
          renderResults();
          return;
        }
        index -= 1;
        return attempt();
      });
    }
    setCategoryNote('');
    return attempt();
  }

  function setCategoryNote(text) {
    var note = $('category-note');
    if (!note) { return; }
    note.textContent = text || '';
    note.hidden = !text;
  }

  /* ------------------------------------------------------ facet options ---- */
  function facetCounts(pool, codeField) {
    var map = new Map();
    pool.forEach(function (entry) {
      var code = entry[codeField];
      if (!code) { return; }
      var item = map.get(code);
      if (!item) {
        item = { value: String(code), label: String(code), count: 0 };
        map.set(code, item);
      }
      item.count += 1;
    });
    return Array.from(map.values());
  }

  /** 颜色/尺码下拉的显示文字：名称 · 代码（没有名称时只显示代码）。 */
  function facetLabels(pool, codeField, nameField) {
    var names = new Map();
    pool.forEach(function (entry) {
      var code = entry[codeField];
      if (!code || names.has(code)) { return; }
      names.set(code, String(entry[nameField] || '').trim());
    });
    return names;
  }

  function fillFacet(select, allLabel, items, names, current) {
    names = names || new Map();
    select.textContent = '';
    var all = document.createElement('option');
    all.value = '';
    all.textContent = allLabel;
    select.appendChild(all);
    items.forEach(function (item) {
      var option = document.createElement('option');
      option.value = item.value;
      var name = names.get(item.value) || '';
      option.textContent = (name ? name + ' · ' : '') + item.value +
        '（' + formatNumber(item.count) + '）';
      select.appendChild(option);
    });
    select.value = current || '';
    if (select.value !== (current || '')) { select.value = ''; }
    return select.value;
  }

  // 主流色系映射：先按英文名 / 中文名关键词归类，认不出就落到「多色/其他」
  var COLOR_FAMILIES = [
    { key: 'white', label: '白色系', hex: '#f4f2ec',
      words: ['off white', 'white', 'ivory', 'cream', 'ecru', '白', '象牙', '本白'] },
    { key: 'black', label: '黑色系', hex: '#111111',
      words: ['black', 'noir', '黑', '乌'] },
    { key: 'gray', label: '灰色系', hex: '#9aa0a6',
      words: ['gray', 'grey', 'silver', 'charcoal', '灰', '银', '炭'] },
    { key: 'beige', label: '米色 / 驼色系', hex: '#d8c7a0',
      words: ['beige', 'sand', 'oatmeal', 'camel', 'khaki', '米', '驼', '燕麦', '卡其', '杏'] },
    { key: 'brown', label: '棕色系', hex: '#7a5230',
      words: ['brown', 'coffee', 'chocolate', '棕', '咖', '褐', '栗'] },
    { key: 'red', label: '红色系', hex: '#c62828',
      words: ['wine', 'burgundy', 'maroon', 'scarlet', 'red', '红', '酒红', '枣'] },
    { key: 'pink', label: '粉色系', hex: '#e784b0',
      words: ['pink', 'rose', '粉', '玫'] },
    { key: 'orange', label: '橙色系', hex: '#e8720c',
      words: ['orange', 'apricot', 'rust', '橙', '橘'] },
    { key: 'yellow', label: '黄色系', hex: '#e6c200',
      words: ['yellow', 'mustard', 'lemon', '黄', '姜黄', '芥末'] },
    { key: 'green', label: '绿色系', hex: '#2f8f43',
      words: ['green', 'olive', 'sage', 'mint', 'teal', 'khaki green', '绿', '橄榄', '军绿', '青绿'] },
    { key: 'blue', label: '蓝色系', hex: '#1c6fa8',
      words: ['blue', 'navy', 'indigo', 'denim', 'sky', '蓝', '藏青', '藏蓝', '靛', '牛仔'] },
    { key: 'purple', label: '紫色系', hex: '#6f42c1',
      words: ['purple', 'lavender', 'lilac', 'violet', '紫', '薰衣草'] }
  ];
  var COLOR_FALLBACK = { key: 'other', label: '多色 / 其他', hex: '#b9b9b9' };

  function colorFamily(name, code) {
    var text = String(name || '').toLowerCase();
    var digits = String(code || '');
    if (!text) { return COLOR_FALLBACK; }
    for (var i = 0; i < COLOR_FAMILIES.length; i += 1) {
      var family = COLOR_FAMILIES[i];
      for (var j = 0; j < family.words.length; j += 1) {
        if (text.indexOf(family.words[j]) !== -1) { return family; }
      }
    }
    // 纯数字色号（例如 03 / 32）无法判断色系
    if (/^\d+$/.test(digits.trim())) { return COLOR_FALLBACK; }
    return COLOR_FALLBACK;
  }

  /** 颜色分面：两列色块，多选；多色/其他用文字按钮。 */
  function fillColorFamilies(items, names, selected) {
    var host = $('color-checks');
    if (!host) { return; }
    var chosen = {};
    (selected || []).forEach(function (value) { chosen[value] = true; });
    var seen = {};
    items.forEach(function (item) {
      var family = colorFamily(names.get(item.value) || '', item.value);
      if (!seen[family.key]) { seen[family.key] = family; }
    });
    var order = COLOR_FAMILIES.map(function (family) { return family.key; }).concat(['other']);
    var signature = order.filter(function (key) { return seen[key]; }).join('|');
    var existing = host.querySelector('.color-grid');
    // 注意：必须先判断再清空 host，否则永远拿不到已有网格，导致每次点击都重建
    if (existing && existing.dataset.signature === signature) {
      // 只是勾选状态变了：更新 aria-pressed，保留元素以播放过渡动画
      Array.prototype.forEach.call(existing.children, function (chip) {
        var on = Boolean(chosen[chip.dataset.value]);
        chip.setAttribute('aria-pressed', on ? 'true' : 'false');
        chip.classList.toggle('is-on', on);
      });
      return;
    }
    host.textContent = '';
    var grid = el('div', 'color-grid');
    grid.dataset.signature = signature;
    var shown = 0;
    order.forEach(function (key) {
      var family = seen[key];
      if (!family) { return; }
      shown += 1;
      var isText = family.key === 'other';
      var chip = el('button', 'color-chip' + (isText ? ' color-chip--text' : ''));
      chip.type = 'button';
      chip.dataset.value = family.key;
      chip.setAttribute('aria-pressed', chosen[key] ? 'true' : 'false');
      chip.setAttribute('aria-label', family.label);
      chip.title = family.label;
      if (chosen[key]) { chip.classList.add('is-on'); }
      if (!isText) {
        // 色块占满整个按钮，不再显示文字（色系名放在 title / aria-label 里）
        var swatch = el('span', 'color-chip__swatch');
        swatch.style.background = family.hex;
        chip.appendChild(swatch);
      } else {
        chip.appendChild(el('span', 'color-chip__label', family.label));
      }
      chip.addEventListener('click', function () {
        var on = chip.getAttribute('aria-pressed') !== 'true';
        chip.setAttribute('aria-pressed', on ? 'true' : 'false');
        chip.classList.toggle('is-on', on);
        if (on) {
          // 冒泡 + 轻微回弹，表示“已激活”
          chip.classList.remove('is-pop');
          void chip.offsetWidth;
          chip.classList.add('is-pop');
          setTimeout(function () { chip.classList.remove('is-pop'); }, 420);
        }
        applyFilters();
      });
      grid.appendChild(chip);
    });
    if (!shown) {
      host.appendChild(el('p', 'muted', '当前条件下没有可选颜色'));
      return;
    }
    host.appendChild(grid);
  }

  function chosenFamilies() {
    var chips = document.querySelectorAll('#color-checks .color-chip[aria-pressed="true"]');
    return Array.prototype.map.call(chips, function (chip) { return chip.dataset.value; });
  }

  /** 市场单选。真正的值仍写在隐藏的 #filter-market 里，逻辑只读那一处。 */
  function renderMarketRadios() {
    var host = $('market-radios');
    var select = $('filter-market');
    if (!host || !select) { return; }
    host.textContent = '';
    Array.prototype.forEach.call(select.options, function (option) {
      var label = el('label', 'radio');
      var input = document.createElement('input');
      input.type = 'radio';
      input.name = 'market';
      input.value = option.value;
      input.checked = option.value === select.value;
      input.addEventListener('change', function () {
        select.value = input.value;
        syncTaxonomyToMarket();
        refreshIndicesThenFilter(true);
      });
      label.appendChild(input);
      label.appendChild(el('span', 'radio__text', option.textContent));
      host.appendChild(label);
    });
  }

  /** 市场变了，分类树跟着换（分类体系没有独立地区选择了）。 */
  function syncTaxonomyToMarket() {
    if (!state.taxonomy) { return; }
    renderTaxonomyForMarket(readFilters().market);
  }

  function setMarket(value) {
    var select = $('filter-market');
    if (!select) { return; }
    select.value = value || '';
    syncTaxonomyToMarket();
    Array.prototype.forEach.call(
      document.querySelectorAll('#market-radios input[type="radio"]'),
      function (input) { input.checked = input.value === (value || ''); }
    );
  }

  /** 价格区间依赖单一市场（单一币种）：没选具体市场时禁用并清空。 */
  function syncPriceInputs(filters) {
    var min = $('filter-price-min');
    var max = $('filter-price-max');
    if (!min || !max) { return; }
    var hasMarket = Boolean(filters.market);
    min.disabled = !hasMarket;
    max.disabled = !hasMarket;
    // 禁用时用占位文字说明原因
    min.placeholder = hasMarket ? '最低' : '请先选择地区';
    max.placeholder = hasMarket ? '最高' : '请先选择地区';
    if (!hasMarket) {
      if (min.value) { min.value = ''; }
      if (max.value) { max.value = ''; }
      filters.priceMin = NaN;
      filters.priceMax = NaN;
    }
  }

  function applyFilters(precomputed) {
    var filters = precomputed || readFilters();
    syncPriceInputs(filters);
    var regions = filters.market
      ? [filters.market]
      : Array.from(state.indices.keys());
    var pool = [];
    regions.forEach(function (region) {
      pool = pool.concat(state.indices.get(region) || []);
    });
    if (!pool.length && !regions.some(function (region) {
      return state.indices.has(region);
    })) {
      // 索引还在路上（或刚失败）：别把它渲染成“没有匹配的记录”
      $('results-summary').textContent = '正在加载搜索索引…';
      $('page-indicator').textContent = '第 1 / 1 页';
      $('entries').textContent = '';
      $('empty-state').hidden = true;
      return;
    }

    // 颜色/尺码的候选项必须来自"当前其它条件筛选之后"的真实交集，
    // 每个分面在统计自己时忽略自己的取值（标准分面行为）
    var withoutColor = Object.assign({}, filters, { families: [] });
    var withoutSize = Object.assign({}, filters, { size: '' });
    var colorPool = pool.filter(function (entry) { return matches(entry, withoutColor); });
    var sizePool = pool.filter(function (entry) { return matches(entry, withoutSize); });
    var colorItems = facetCounts(colorPool, 'color_display_code');
    var sizeItems = facetCounts(sizePool, 'size_display_code');
    var colorNames = facetLabels(colorPool, 'color_display_code', 'color_name');
    var sizeNames = facetLabels(sizePool, 'size_display_code', 'size_label');

    if (filters.size && !sizeItems.some(function (i) { return i.value === filters.size; })) {
      filters.size = '';
    }
    fillColorFamilies(colorItems, colorNames, filters.families);
    filters.families = chosenFamilies();
    fillFacet($('filter-size'), '全部尺码', sizeItems, sizeNames, filters.size);

    var matched = pool.filter(function (entry) { return matches(entry, filters); });
    state.records = sortRecords(matched, filters);
    state.groups = filters.grouped ? groupRecords(state.records) : [];
    if (filters.grouped) { state.groups = sortGroups(state.groups, filters); }
    state.items = filters.grouped ? state.groups : state.records;
    state.categoryQuery = filters.category || '';
    state.page = 0;

    renderResults();
  }

  /* ------------------------------------------------- product-level grouping - */
  function stockRank(entryOrStatus) {
    var status = typeof entryOrStatus === 'string'
      ? entryOrStatus
      : (entryOrStatus && entryOrStatus.stock_status) || 'unknown';
    var rank = STOCK_RANK[status];
    return rank === undefined ? 9 : rank;
  }

  function betterVariant(candidate, current) {
    if (!current) { return true; }
    var rankA = stockRank(candidate);
    var rankB = stockRank(current);
    if (rankA !== rankB) { return rankA < rankB; }
    var priceA = Number(candidate.price_current);
    var priceB = Number(current.price_current);
    if (isFinite(priceA) && isFinite(priceB) && priceA !== priceB) { return priceA < priceB; }
    return false;
  }

  function groupRecords(records) {
    var order = [];
    var map = new Map();
    records.forEach(function (entry) {
      var key = (entry.region_code || '') + '|' +
        (entry.product_url_key || entry.cn_product_code || entry.variant_key);
      var group = map.get(key);
      if (!group) {
        group = {
          key: key, records: [], colors: [], sizes: [],
          names: { color: new Map(), size: new Map() }, matrix: {}
        };
        map.set(key, group);
        order.push(key);
      }
      group.records.push(entry);
      var color = entry.color_display_code || '';
      var size = entry.size_display_code || '';
      if (!group.matrix[color]) {
        group.colors.push(color);
        group.matrix[color] = {};
        group.names.color.set(color, String(entry.color_name || '').trim());
      }
      if (group.sizes.indexOf(size) === -1) {
        group.sizes.push(size);
        group.names.size.set(size, String(entry.size_label || '').trim());
      }
      var existing = group.matrix[color][size];
      if (!existing || betterVariant(entry, existing)) {
        group.matrix[color][size] = entry;
      }
    });
    return order.map(function (key) { return map.get(key); });
  }

  /** 合并成卡片后，按卡片级指标再排一次（价格取该商品最低价）。 */
  function sortGroups(groups, filters) {
    var copy = groups.slice();
    var minPrice = function (group) {
      var values = group.records.map(function (item) { return Number(item.price_current); })
        .filter(function (value) { return isFinite(value) && value > 0; });
      return values.length ? Math.min.apply(null, values) : Infinity;
    };
    var maxPrice = function (group) {
      var values = group.records.map(function (item) { return Number(item.price_current); })
        .filter(function (value) { return isFinite(value) && value > 0; });
      return values.length ? Math.max.apply(null, values) : -Infinity;
    };
    switch (filters.sort) {
      case 'price_asc':
        copy.sort(function (a, b) { return minPrice(a) - minPrice(b); });
        break;
      case 'price_desc':
        copy.sort(function (a, b) { return maxPrice(b) - maxPrice(a); });
        break;
      case 'name':
        copy.sort(function (a, b) {
          return String(a.records[0].product_name || '')
            .localeCompare(String(b.records[0].product_name || ''), 'en');
        });
        break;
      case 'stock':
        copy.sort(function (a, b) {
          return stockRank(bestVariant(a)) - stockRank(bestVariant(b));
        });
        break;
      case 'captured_desc':
        copy.sort(function (a, b) {
          return String(b.records[0].captured_at_utc || '')
            .localeCompare(String(a.records[0].captured_at_utc || ''));
        });
        break;
      default:
        break;
    }
    return copy;
  }

  function bestVariant(group) {
    var best = null;
    group.records.forEach(function (entry) {
      if (betterVariant(entry, best)) { best = entry; }
    });
    return best || group.records[0];
  }

  function bestSizeForColor(group, color, preferred) {
    var row = group.matrix[color] || {};
    if (preferred && row[preferred]) { return preferred; }
    var best = null;
    group.sizes.forEach(function (size) {
      var entry = row[size];
      if (!entry) { return; }
      if (!best || betterVariant(entry, row[best])) { best = size; }
    });
    return best;
  }

  function renderResults() {
    var list = $('entries');
    var empty = $('empty-state');
    list.textContent = '';
    var items = state.items || state.records;
    var total = items.length;
    var pageSize = state.pageSize > 0 ? state.pageSize : Math.max(total, 1);
    var pages = Math.max(1, Math.ceil(total / pageSize));
    if (state.page >= pages) { state.page = pages - 1; }
    if (state.page < 0) { state.page = 0; }
    var start = state.page * pageSize;
    var end = Math.min(total, start + pageSize);
    var grouped = Boolean(state.groups && state.groups.length);
    for (var i = start; i < end; i += 1) {
      list.appendChild(grouped ? renderCard(null, items[i]) : renderCard(items[i]));
    }
    var variants = state.records.length;
    var summary;
    if (!total) {
      summary = '没有匹配的记录。';
    } else if (grouped) {
      summary = formatNumber(total) + ' 件';
      $('results-summary').title = '匹配 ' + formatNumber(variants) + ' 条变体 / ' +
        formatNumber(total) + ' 个商品，当前显示第 ' + formatNumber(start + 1) + '–' +
        formatNumber(end) + ' 个商品';
    } else {
      summary = formatNumber(total) + ' 件';
      $('results-summary').title = '匹配 ' + formatNumber(variants) + ' 条变体记录，当前显示第 ' +
        formatNumber(start + 1) + '–' + formatNumber(end) + ' 条';
    }
    $('results-summary').textContent = summary;
    $('page-indicator').textContent = '第 ' + formatNumber(state.page + 1) + ' / ' +
      formatNumber(pages) + ' 页';
    $('page-prev').disabled = state.page <= 0;
    $('page-first').disabled = state.page <= 0;
    $('page-next').disabled = state.page >= pages - 1;
    $('page-last').disabled = state.page >= pages - 1;
    var jump = $('page-jump');
    jump.max = String(pages);
    jump.value = total ? String(state.page + 1) : '';
    jump.disabled = pages <= 1;
    empty.hidden = total > 0;
  }

  function goToPage(page) {
    var total = (state.items || state.records).length;
    var pageSize = state.pageSize > 0 ? state.pageSize : Math.max(total, 1);
    var pages = Math.max(1, Math.ceil(total / pageSize));
    state.page = Math.min(Math.max(0, page), pages - 1);
    renderResults();
    var host = $('results');
    if (host && host.scrollIntoView) {
      host.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  /* ------------------------------------------------------------ product card */
  //: 色带 = 250% 按钮宽，可见窗口 40%；可移动 150%（按按钮宽计）
  var BAND_TRAVEL = 150;

  var CARD_STOCK_LABEL = {
    in_stock: '有货',
    partial: '部分有货',
    preorder: '预售',
    out_of_stock: '缺货',
    not_listed: '未上架',
    unknown: '未知'
  };

  /** 商品级库存概览：卡片左侧色条与「库存/详情」方块都按它计算。 */
  function stockSummary(group, entry) {
    var records = group ? group.records : [entry];
    var counts = { in_stock: 0, low_stock: 0, preorder: 0, out_of_stock: 0, not_listed: 0, unknown: 0 };
    records.forEach(function (item) {
      var status = item.stock_status || 'unknown';
      counts[status] = (counts[status] || 0) + 1;
    });
    var total = records.length || 1;
    var available = counts.in_stock + counts.low_stock;
    var ratio = total ? available / total : 0;
    var key = 'unknown';
    if (available === total) { key = 'in_stock'; }
    else if (available > 0) { key = 'partial'; }
    else if (counts.preorder) { key = 'preorder'; }
    else if (counts.out_of_stock === total) { key = 'out_of_stock'; }
    else if (counts.not_listed === total) { key = 'not_listed'; }
    return {
      key: key,
      label: CARD_STOCK_LABEL[key],
      available: available,
      total: total,
      ratio: ratio,
      percent: Math.round(ratio * 100)
    };
  }

  function priceRangeText(group, entry) {
    var records = group ? group.records : [entry];
    var prices = records.map(function (item) { return Number(item.price_current); })
      .filter(function (value) { return isFinite(value) && value > 0; });
    if (!prices.length) { return '未提供'; }
    var currency = (records[0] && records[0].currency_code) || '';
    var min = Math.min.apply(null, prices);
    var max = Math.max.apply(null, prices);
    var fmt = function (value) {
      return (currency ? value.toFixed(2) + ' ' + currency : value.toFixed(2));
    };
    return min === max ? fmt(min) : fmt(min) + ' – ' + fmt(max);
  }

  /**
   * 卡片上只显示 6 位商品 ID：
   *   E484164-000 -> 484164 ；u0000000067773 -> 67773（去掉前导 0）
   * 完整代码仍保留在完整记录里。
   */
  function cardIdText(entry) {
    var token = entry.product_url_key || entry.cn_product_code ||
      entry.official_l2_id || entry.variant_key || '';
    if (token && token.indexOf('|') !== -1) {
      token = token.split('|').pop();
    }
    token = String(token || '').trim();
    if (!token) { return 'ID: —'; }
    var official = token.match(/^[Ee](\d{6})/);
    if (official) { return 'ID: ' + official[1]; }
    if (/^[Uu]0*\d+$/.test(token)) {
      return 'ID: ' + token.replace(/^[Uu]0*/, '');
    }
    return 'ID: ' + token;
  }

  function paintImage(img, node, entry) {
    var src = thumbnailFor(entry);
    if (!src) {
      img.hidden = true;
      node.classList.add('pcard--no-thumb');
      return;
    }
    node.classList.remove('pcard--no-thumb');
    if (img.getAttribute('src') === src && !img.hidden) { return; }
    var info = state.thumbs[(entry.region_code || '') + '|' +
      (entry.product_url_key || entry.cn_product_code || '')] || {};
    img.dataset.fallback = info.fallback || '';
    img.onerror = function () {
      var fallback = img.dataset.fallback;
      if (fallback) {
        img.dataset.fallback = '';
        img.setAttribute('src', fallback);
        return;
      }
      img.hidden = true;
      node.classList.add('pcard--no-thumb');
    };
    img.setAttribute('src', src);
    img.hidden = false;
  }

  /**
   * 商品卡：按设计稿只保留 图片 / 商品名 / ID / 地区 / 价格 / 库存·详情，
   * 其余信息（颜色尺码、分类、变体键、采集时间、全部字段）都收进完整记录。
   */
  function renderCard(entry, group) {
    var node = el('article', 'pcard');
    var base = entry || (group && group.records[0]) || {};
    var summary = stockSummary(group, entry);
    node.setAttribute('data-stock', summary.key);
    node.dataset.stock = summary.key;

    node.appendChild(el('span', 'pcard__rail'));

    var media = el('div', 'pcard__media');
    var img = document.createElement('img');
    img.className = 'pcard__img';
    img.alt = '';
    img.loading = 'lazy';
    img.decoding = 'async';
    img.referrerPolicy = 'no-referrer';
    img.hidden = true;
    media.appendChild(img);
    node.appendChild(media);

    var body = el('div', 'pcard__body');
    var logo = document.createElement('img');
    logo.className = 'pcard__logo';
    logo.src = './assets/uniqlo-mono.svg';
    logo.alt = 'UNIQLO';
    logo.width = 34;
    logo.height = 34;
    logo.loading = 'lazy';
    // logo 链接到该商品的官方商品页
    var productUrl = String(base.product_url || '').trim();
    if (productUrl) {
      var logoLink = document.createElement('a');
      logoLink.className = 'pcard__logo-link';
      logoLink.href = productUrl;
      logoLink.target = '_blank';
      logoLink.rel = 'noopener noreferrer';
      logoLink.title = '在 UNIQLO 官网查看该商品';
      logoLink.setAttribute('aria-label', '在官网查看该商品');
      logoLink.appendChild(logo);
      body.appendChild(logoLink);
    } else {
      body.appendChild(logo);
    }

    var title = el('h3', 'pcard__title');
    var titleBtn = el('button', 'pcard__title-btn',
      textOrUnknown(base.product_name || base.product_url_key));
    titleBtn.type = 'button';
    titleBtn.title = '查看完整记录';
    title.appendChild(titleBtn);
    body.appendChild(title);

    body.appendChild(el('p', 'pcard__id', cardIdText(base)));

    var meta = el('dl', 'pcard__meta');
    var regionCell = el('div');
    regionCell.appendChild(el('dt', null, '地区'));
    regionCell.appendChild(el('dd', null, base.region_code || '—'));
    var priceCell = el('div');
    priceCell.appendChild(el('dt', null, '价格'));
    var priceText = priceRangeText(group, entry);
    var priceValue = el('dd', null, priceText);
    if (priceText.indexOf('–') !== -1) { priceValue.classList.add('pcard__price--range'); }
    priceCell.appendChild(priceValue);
    meta.appendChild(regionCell);
    meta.appendChild(priceCell);
    body.appendChild(meta);

    var action = el('button', 'pcard__action');
    action.type = 'button';
    action.setAttribute('aria-expanded', 'false');
    // 按钮 = 黑描边 + 网点底纹（按库存百分比从左往右填色）+ 黑色文字
    var halftone = el('span', 'pcard__halftone');
    var colorLayer = el('span', 'pcard__halftone-color');
    var band = el('span', 'pcard__halftone-band');
    colorLayer.appendChild(band);
    halftone.appendChild(colorLayer);
    action.appendChild(halftone);
    action.appendChild(el('span', 'pcard__action-label', '库存/详情'));
    body.appendChild(action);

    node.appendChild(body);

    var detailWrap = el('div', 'pcard__detail-wrap');
    var detail = el('div', 'pcard__detail');
    detailWrap.appendChild(detail);
    node.appendChild(detailWrap);

    var records = group ? group.records.slice() : [entry];
    var selectedKey = (group ? bestVariant(group) : entry).variant_key;
    var open = false;

    function selectedRecord() {
      return records.filter(function (item) { return item.variant_key === selectedKey; })[0] ||
        records[0];
    }

    function paintStock() {
      var current = stockSummary(
        group ? { records: records } : null,
        records[0]
      );
      // 单变体卡按自身状态显示；合并卡按整体可用比例显示
      node.dataset.stock = current.key;
      node.className = node.className.replace(/\s*\bpcard--stock-\S+/g, '');
      node.classList.add('pcard--stock-' + current.key);
      node.classList.add(current.key === 'in_stock' ? 'pcard--available' : 'pcard--unavailable');
      action.className = 'pcard__action';
      action.dataset.stock = current.key;
      // 网点整块填满，用**色相**表示库存：绿(充足) → 黄 → 橙(偏少)；0% 只剩灰网点
      // 同一条色带（绿→黄→橙），按库存比例截取不同的一段：库存越多越靠左（绿），越少越靠右（橙）
      action.dataset.tone = current.ratio > 0 ? 'band' : 'none';
      var offset = (1 - current.ratio) * BAND_TRAVEL;
      band.style.setProperty('--pos', offset.toFixed(1));
      action.title = '可购买 ' + current.available + '/' + current.total +
        '（' + current.percent + '%）';
    }

    function toggle(force) {
      open = typeof force === 'boolean' ? force : !open;
      // 高度用 grid-template-rows 0fr -> 1fr 过渡，展开/收起都有动画
      detailWrap.classList.toggle('is-open', open);
      node.classList.toggle('is-open', open);
      detail.setAttribute('aria-hidden', open ? 'false' : 'true');
      action.setAttribute('aria-expanded', open ? 'true' : 'false');
      titleBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (!open) { return; }
      if (!detail.dataset.loaded) {
        detail.innerHTML = '<div class="record__loading">正在加载完整记录…</div>';
        loadRecord();
      }
    }

    function selectVariant(key) {
      selectedKey = key;
      var rows = detail.querySelectorAll('.record__variant');
      Array.prototype.forEach.call(rows, function (row) {
        row.classList.toggle('is-selected', row.dataset.key === key);
      });
      delete detail.dataset.loaded;
      if (open) {
        detail.innerHTML = '<div class="record__loading">正在加载完整记录…</div>';
        loadRecord();
      }
    }

    function loadRecord() {
      var current = selectedRecord();
      loadPartition(current.partition)
        .then(function (rows) {
          var record = rows.filter(function (item) {
            return item.variant_key === current.variant_key;
          })[0];
          detail.dataset.loaded = '1';
          detail.textContent = '';
          detail.appendChild(buildRecordPanel({
            entry: current,
            record: record,
            records: records,
            group: group,
            summary: summary,
            onSelect: selectVariant
          }));
        })
        .catch(function (error) {
          detail.textContent = '';
          detail.appendChild(el('p', 'status status--error',
            '记录分区加载失败：' + error.message));
          var retry = el('button', 'button button--ghost', '重试加载');
          retry.type = 'button';
          retry.addEventListener('click', function () {
            delete detail.dataset.loaded;
            detail.innerHTML = '<div class="record__loading">正在加载完整记录…</div>';
            loadRecord();
          });
          detail.appendChild(retry);
        });
    }

    titleBtn.addEventListener('click', function () { toggle(); });
    action.addEventListener('click', function () { toggle(); });

    paintStock();
    var first = selectedRecord();
    paintImage(img, node, first);
    return node;
  }

  /** 颜色 / 尺码圆角选项卡：默认选中当前变体，尺寸紧凑。 */
  function buildVariantTabs(options, entry) {
    var wrap = el('section', 'vtabs');
    var records = options.records;
    var colors = [];
    var sizes = [];
    var names = { color: new Map(), size: new Map() };
    var matrix = {};
    records.forEach(function (item) {
      var color = item.color_display_code || '';
      var size = item.size_display_code || '';
      if (!matrix[color]) {
        matrix[color] = {};
        colors.push(color);
        names.color.set(color, String(item.color_name || '').trim());
      }
      if (sizes.indexOf(size) === -1) {
        sizes.push(size);
        names.size.set(size, String(item.size_label || '').trim());
      }
      matrix[color][size] = item;
    });

    var current = records.filter(function (item) {
      return item.variant_key === entry.variant_key;
    })[0] || records[0];
    var selection = {
      color: current.color_display_code || '',
      size: current.size_display_code || ''
    };

    var head = el('div', 'vtabs__head');
    head.appendChild(el('h4', 'record__subtitle',
      '颜色 / 尺码：共 ' + records.length + ' 条变体'));
    var summary = el('p', 'vtabs__summary');
    head.appendChild(summary);
    wrap.appendChild(head);

    function row(label, values, kind) {
      var line = el('div', 'vtabs__row');
      line.appendChild(el('span', 'vtabs__label', label));
      var box = el('div', 'vtabs__pills');
      values.forEach(function (value) {
        var pill = el('button', 'vtabs__pill');
        pill.type = 'button';
        pill.dataset.value = value;
        pill.dataset.kind = kind;
        var name = names[kind].get(value) || '';
        pill.textContent = name || value || '未提供';
        pill.title = (name ? name + ' · ' : '') + (value || '未提供');
        if (kind === 'size') {
          var record = (matrix[selection.color] || {})[value];
          var dot = el('span', 'vtabs__dot');
          dot.className = 'vtabs__dot is-' + (record ? (record.stock_status || 'unknown') : 'unavailable');
          pill.appendChild(dot);
        }
        box.appendChild(pill);
      });
      line.appendChild(box);
      wrap.appendChild(line);
      return box;
    }

    var colorBox = row('颜色', colors, 'color');
    var sizeBox = row('尺码', sizes, 'size');

    function paint() {
      Array.prototype.forEach.call(colorBox.children, function (pill) {
        var on = pill.dataset.value === selection.color;
        pill.classList.toggle('is-selected', on);
        pill.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      Array.prototype.forEach.call(sizeBox.children, function (pill) {
        var on = pill.dataset.value === selection.size;
        pill.classList.toggle('is-selected', on);
        pill.setAttribute('aria-pressed', on ? 'true' : 'false');
        var record = (matrix[selection.color] || {})[pill.dataset.value];
        var dot = pill.querySelector('.vtabs__dot');
        if (dot) {
          dot.className = 'vtabs__dot is-' +
            (record ? (record.stock_status || 'unknown') : 'unavailable');
        }
      });
      var picked = (matrix[selection.color] || {})[selection.size] || current;
      var stock = STOCK_LABELS[picked.stock_status] || picked.stock_status || '未知';
      summary.textContent = '当前：' + (names.color.get(selection.color) || selection.color || '—') +
        ' · ' + (names.size.get(selection.size) || selection.size || '—') +
        ' — ' + stock + ' · ' + formatPrice(picked.price_current, picked.currency_code);
    }

    function pickColor(value) {
      selection.color = value;
      if (!(matrix[value] || {})[selection.size]) {
        var available = sizes.filter(function (size) { return (matrix[value] || {})[size]; });
        if (available.length) { selection.size = available[0]; }
      }
      paint();
      var picked = (matrix[selection.color] || {})[selection.size];
      if (picked) { options.onSelect(picked.variant_key); }
    }

    colorBox.addEventListener('click', function (event) {
      var pill = event.target.closest ? event.target.closest('.vtabs__pill') : null;
      if (pill) { pickColor(pill.dataset.value); }
    });
    sizeBox.addEventListener('click', function (event) {
      var pill = event.target.closest ? event.target.closest('.vtabs__pill') : null;
      if (!pill) { return; }
      var value = pill.dataset.value;
      if (!(matrix[selection.color] || {})[value]) {
        var other = colors.filter(function (color) { return (matrix[color] || {})[value]; })[0];
        if (!other) { return; }
        selection.color = other;
      }
      selection.size = value;
      paint();
      var picked = (matrix[selection.color] || {})[selection.size];
      if (picked) { options.onSelect(picked.variant_key); }
    });

    paint();
    return wrap;
  }

  /** 完整记录：卡片上被删掉的信息 + 该变体的全部字段。 */
  function buildRecordPanel(options) {
    var record = options.record || {};
    var entry = options.entry;
    var panel = el('section', 'record');

    // 1) 颜色 / 尺码（加粗标题，独占一行）
    panel.appendChild(buildVariantTabs(options, entry));

    // 2) 字段明细（加粗标题，独占一行）
    panel.appendChild(el('h4', 'record__subtitle',
      '字段明细：' + (entry.variant_key || '')));
    if (!options.record) {
      panel.appendChild(el('p', 'muted', '该记录不在声明分区中，请重新构建网页数据。'));
      return panel;
    }
    var fieldGrid = el('div', 'record__fields');
    Object.keys(record).forEach(function (key) {
      var value = record[key];
      if (value === null || value === undefined || value === '') { value = '未提供'; }
      var cell = el('div', 'record__field');
      cell.appendChild(el('span', 'record__field-key', key));
      var val = el('span', 'record__field-value');
      if (key === 'product_url' || key === 'source_listing_url' ||
          key === 'canonical_url' || key === 'main_image_url' ||
          key === 'variant_url') {
        var link = el('a', null, String(value));
        link.href = String(value);
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        val.appendChild(link);
      } else {
        var full = String(value);
        if (full.length > 140) {
          var short = document.createElement('span');
          short.textContent = full.slice(0, 140) + '… ';
          var more = el('button', 'record__more', '显示全部');
          more.type = 'button';
          more.addEventListener('click', function () {
            short.textContent = full;
            more.remove();
          });
          val.appendChild(short);
          val.appendChild(more);
        } else {
          val.textContent = full;
        }
      }
      cell.appendChild(val);
      fieldGrid.appendChild(cell);
    });
    panel.appendChild(fieldGrid);

    // 3) 商品信息（商品名 / 代码 / 地区 / 币种 / 库存概览 …）
    var facts = el('dl', 'record__facts');
    var push = function (label, value, isLink) {
      var cell = el('div');
      cell.appendChild(el('dt', null, label));
      var dd = el('dd');
      if (isLink && value && value !== '未提供') {
        var link = el('a', null, String(value));
        link.href = String(value);
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        dd.appendChild(link);
      } else {
        dd.textContent = String(value === undefined || value === null || value === ''
          ? '未提供' : value);
      }
      cell.appendChild(dd);
      facts.appendChild(cell);
    };
    push('商品名', entry.product_name);
    push('商品代码', entry.product_url_key || entry.cn_product_code);
    push('地区', entry.region_code);
    push('币种', entry.currency_code);
    push('价格区间', priceRangeText(options.group, entry));
    push('库存概览', options.summary.label + '（' + options.summary.available + '/' +
      options.summary.total + ' 个变体可购买）');
    push('分类（主）', entry.category_path);
    push('分类（全部）', entry.category_paths || entry.category_path);
    push('官网商品页', entry.product_url, true);
    panel.appendChild(facts);
    return panel;
  }

  /* ------------------------------------------------------------------ events */
  function debounce(fn, wait) {
    var handle = null;
    return function () {
      var args = arguments;
      var context = this;
      clearTimeout(handle);
      handle = setTimeout(function () { fn.apply(context, args); }, wait);
    };
  }

  function wireEvents() {
    $('filter-q').addEventListener('input', debounce(function () { applyFilters(); }, SEARCH_DEBOUNCE_MS));
    if ($('search-go')) {
      $('search-go').addEventListener('click', function () { applyFilters(); });
    }
    if ($('search-form')) {
      $('search-form').addEventListener('submit', function (event) {
        event.preventDefault();
        applyFilters();
      });
    }
    if ($('filter-category')) {
      $('filter-category').addEventListener('input',
        debounce(function () { applyFilters(); }, SEARCH_DEBOUNCE_MS));
    }
    $('filter-price-min').addEventListener('input', debounce(function () { applyFilters(); }, SEARCH_DEBOUNCE_MS));
    $('filter-price-max').addEventListener('input', debounce(function () { applyFilters(); }, SEARCH_DEBOUNCE_MS));
    if ($('color-checks')) {
      $('color-checks').addEventListener('change', function () { applyFilters(); });
    }
    ['filter-department', 'filter-stock', 'filter-sort', 'filter-size',
     'group-products'].forEach(function (id) {
      $(id).addEventListener('change', function () { applyFilters(); });
    });
    if ($('filter-apply')) {
      $('filter-apply').addEventListener('click', function () { applyFilters(); });
    }
    $('filter-reset').addEventListener('click', function () {
      $('filter-q').value = '';
      if ($('filter-category')) { $('filter-category').value = ''; }
      $('filter-price-min').value = '';
      $('filter-price-max').value = '';
      $('filter-department').value = '';
      $('filter-stock').value = '';
      $('filter-size').value = '';
      $('filter-sort').value = 'relevance';
      if ($('group-products')) { $('group-products').checked = true; }
      Array.prototype.forEach.call(
        document.querySelectorAll('#color-checks .color-chip'),
        function (chip) {
          chip.setAttribute('aria-pressed', 'false');
          chip.classList.remove('is-on', 'is-pop');
        }
      );
      applyFilters();
    });
    $('page-size').addEventListener('change', function () {
      var size = parseInt($('page-size').value, 10);
      state.pageSize = isNaN(size) ? DEFAULT_PAGE_SIZE : size;
      state.page = 0;
      renderResults();
    });
    $('page-first').addEventListener('click', function () { goToPage(0); });
    $('page-prev').addEventListener('click', function () { goToPage(state.page - 1); });
    $('page-next').addEventListener('click', function () { goToPage(state.page + 1); });
    $('page-last').addEventListener('click', function () {
      var total = state.records.length;
      var pageSize = state.pageSize > 0 ? state.pageSize : Math.max(total, 1);
      goToPage(Math.max(0, Math.ceil(total / pageSize) - 1));
    });
    $('page-jump').addEventListener('change', function () {
      var target = parseInt($('page-jump').value, 10);
      if (!isNaN(target)) { goToPage(target - 1); } else { renderResults(); }
    });
    $('page-jump').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        var target = parseInt($('page-jump').value, 10);
        if (!isNaN(target)) { goToPage(target - 1); }
      }
    });
    $('global-retry').addEventListener('click', bootstrap);
    initSidebar();
  }

  /* ---------------------------------------------------------------- sidebar */
  var sidebar = { isMobile: false, close: function () {} };

  function initSidebar() {
    var toggle = $('sidebar-toggle');
    var close = $('sidebar-close');
    var backdrop = $('sidebar-backdrop');
    if (!toggle) { return; }
    var desktop = window.matchMedia('(min-width: 1024px)');

    function setOpen(open) {
      sidebar.isMobile = !desktop.matches;
      document.body.classList.toggle('sidebar-open', open);
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (backdrop) { backdrop.hidden = !open || desktop.matches; }
    }

    sidebar.close = function () {
      if (!sidebar.isMobile) { return; }
      setOpen(false);
    };
    // 桌面默认展开（2:8 分栏），移动端默认收起（主体只有商品目录）
    setOpen(desktop.matches);
    toggle.addEventListener('click', function () {
      setOpen(!document.body.classList.contains('sidebar-open'));
    });
    if (close) { close.addEventListener('click', function () { setOpen(false); }); }
    if (backdrop) { backdrop.addEventListener('click', function () { setOpen(false); }); }
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { setOpen(false); }
    });
    var onChange = function (event) { setOpen(event.matches); };
    if (desktop.addEventListener) {
      desktop.addEventListener('change', onChange);
    } else if (desktop.addListener) {
      desktop.addListener(onChange);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      wireEvents();
      bootstrap();
    });
  } else {
    wireEvents();
    bootstrap();
  }
})();

