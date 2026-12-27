/* Read-only Data Table Explorer controller.
 * Builds all DOM nodes with createElement and textContent only.
 */
(function (root) {
  "use strict";

  var STRATEGY_LABELS = {
    gsi_query: "GSI Query",
    pk_query: "PK Query",
    get_item: "GetItem",
    bounded_scan: "Bounded Scan",
    sqlite_query: "SQLite",
  };

  function pad2(n) {
    return n < 10 ? "0" + n : String(n);
  }

  /**
   * Convert a Unix epoch seconds TTL value to Asia/Taipei (UTC+8) string.
   * Returns { formatted, expired, raw } or null if not a valid positive integer.
   */
  function formatTtlTaipei(ttlVal, nowSec) {
    var num;
    if (typeof ttlVal === "number") {
      num = ttlVal;
    } else if (typeof ttlVal === "string" && /^\d+$/.test(ttlVal.trim())) {
      num = Number(ttlVal.trim());
    } else {
      return null;
    }
    if (!Number.isFinite(num) || num <= 0 || Math.floor(num) !== num) {
      return null;
    }
    var currentSec =
      typeof nowSec === "number" && Number.isFinite(nowSec)
        ? nowSec
        : Math.floor(Date.now() / 1000);
    var d = new Date((num + 8 * 3600) * 1000);
    var formatted =
      d.getUTCFullYear() +
      "-" +
      pad2(d.getUTCMonth() + 1) +
      "-" +
      pad2(d.getUTCDate()) +
      " " +
      pad2(d.getUTCHours()) +
      ":" +
      pad2(d.getUTCMinutes()) +
      ":" +
      pad2(d.getUTCSeconds()) +
      " (UTC+8)";
    return {
      formatted: formatted,
      expired: num < currentSec,
      raw: num,
    };
  }

  function truncateCell(val, maxChars) {
    var limit = typeof maxChars === "number" && maxChars > 0 ? maxChars : 90;
    if (val === null || val === undefined) {
      return "";
    }
    var text;
    if (typeof val === "object") {
      try {
        text = JSON.stringify(val);
      } catch (_e) {
        text = String(val);
      }
    } else {
      text = String(val);
    }
    if (text.length <= limit) {
      return text;
    }
    return text.slice(0, limit) + "…";
  }

  function formatBytes(bytes) {
    if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) {
      return null;
    }
    if (bytes < 1024) {
      return bytes + " B";
    }
    if (bytes < 1024 * 1024) {
      return (bytes / 1024).toFixed(1) + " KB";
    }
    return (bytes / (1024 * 1024)).toFixed(2) + " MB";
  }

  var exportedUtils = {
    formatTtlTaipei: formatTtlTaipei,
    truncateCell: truncateCell,
    formatBytes: formatBytes,
  };

  if (typeof module !== "undefined" && module.exports) {
    module.exports = exportedUtils;
    return;
  }

  // Browser controller
  var state = {
    initialized: false,
    loadedOnce: false,
    backend: null,
    countMode: null,
    countNote: "",
    tables: [],
    exactCounts: Object.create(null),
    activeTableName: null,
    pendingTableName: null,
    rowsPayload: null,
    cursorStack: [],
    currentCursor: null,
    selectedRowIdx: null,
    selectedRowData: null,
    loadingList: false,
    loadingRows: false,
    loadingExact: false,
    onTableChange: null,
    onOpenTrace: null,
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function clearChildren(node) {
    if (!node) {
      return;
    }
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function el(tag, props, children) {
    var node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (key) {
        var val = props[key];
        if (val === null || val === undefined) {
          return;
        }
        if (key === "className") {
          node.className = val;
        } else if (key === "text") {
          node.textContent = String(val);
        } else if (key === "dataset") {
          Object.keys(val).forEach(function (dk) {
            node.dataset[dk] = String(val[dk]);
          });
        } else if (key.indexOf("on") === 0 && typeof val === "function") {
          node.addEventListener(key.slice(2).toLowerCase(), val);
        } else {
          node.setAttribute(key, String(val));
        }
      });
    }
    if (Array.isArray(children)) {
      children.forEach(function (child) {
        if (child === null || child === undefined) {
          return;
        }
        if (typeof child === "string" || typeof child === "number") {
          node.appendChild(document.createTextNode(String(child)));
        } else {
          node.appendChild(child);
        }
      });
    }
    return node;
  }

  function getActiveTableMeta() {
    for (var i = 0; i < state.tables.length; i += 1) {
      if (state.tables[i].name === state.activeTableName) {
        return state.tables[i];
      }
    }
    return null;
  }

  function setErrorBanner(message) {
    var banner = byId("tables-error-banner");
    var textEl = byId("tables-error-text");
    if (!banner || !textEl) {
      return;
    }
    if (!message) {
      banner.classList.add("hidden");
      textEl.textContent = "";
      return;
    }
    textEl.textContent = message;
    banner.classList.remove("hidden");
  }

  function formatSidebarCount(tableMeta) {
    var exact = state.exactCounts[tableMeta.name];
    if (exact) {
      return exact.capped ? exact.count + "+ (上限)" : String(exact.count);
    }
    if (tableMeta.error) {
      return "ERR";
    }
    if (tableMeta.item_count === null || tableMeta.item_count === undefined) {
      return "-";
    }
    if (tableMeta.count_mode === "approx") {
      return "~" + tableMeta.item_count + " 近似";
    }
    return String(tableMeta.item_count);
  }

  function renderTableList() {
    var listEl = byId("tables-list");
    var noteEl = byId("tables-count-note");
    clearChildren(listEl);

    if (noteEl && state.countNote) {
      noteEl.textContent = state.countNote;
    }

    if (state.loadingList) {
      listEl.appendChild(el("div", { className: "empty-cell", text: "載入資料表清單中..." }));
      return;
    }

    if (state.tables.length === 0) {
      listEl.appendChild(el("div", { className: "empty-cell", text: "無可用資料表。" }));
      return;
    }

    state.tables.forEach(function (tbl) {
      var isActive = tbl.name === state.activeTableName;
      var badges = [];
      if (tbl.gsi) {
        badges.push(el("span", { className: "mini-tag", text: "GSI" }));
      }
      if (tbl.has_ttl) {
        badges.push(el("span", { className: "mini-tag", text: "TTL" }));
      }
      if (tbl.error) {
        badges.push(el("span", { className: "mini-tag mini-tag-err", text: "讀取異常" }));
      }

      var countText = formatSidebarCount(tbl);
      var countClass = "table-nav-count";
      if (tbl.error) {
        countClass += " is-err";
      } else if (state.exactCounts[tbl.name]) {
        countClass += " is-exact";
      } else if (tbl.count_mode === "approx") {
        countClass += " is-approx";
      }

      var btn = el(
        "button",
        {
          type: "button",
          role: "option",
          "aria-selected": isActive ? "true" : "false",
          className: "table-nav-item" + (isActive ? " active" : ""),
          dataset: { tableName: tbl.name },
          onClick: function () {
            selectTable(tbl.name, true);
          },
        },
        [
          el("div", { className: "table-nav-top" }, [
            el("span", { className: "table-nav-label", text: tbl.label }),
            el("span", { className: countClass, text: countText }),
          ]),
          el("div", { className: "table-nav-bottom" }, [
            el("code", { className: "table-nav-slug", text: tbl.name }),
            el("span", { className: "table-nav-tags" }, badges),
          ]),
        ]
      );
      listEl.appendChild(btn);
    });
  }

  function renderTableHeader() {
    var meta = getActiveTableMeta();
    var labelEl = byId("table-active-label");
    var slugEl = byId("table-active-slug");
    var stratEl = byId("table-strategy-badge");
    var descEl = byId("table-active-desc");
    var countBox = byId("table-count-box");
    var countDisp = byId("table-count-display");
    var exactBtn = byId("table-exact-count-btn");
    var schemaBar = byId("table-schema-bar");

    if (!meta) {
      labelEl.textContent = "請從左側選擇資料表";
      slugEl.classList.add("hidden");
      stratEl.classList.add("hidden");
      descEl.textContent =
        "純唯讀瀏覽器，支援有界分頁、PK/GSI 查詢、TTL 台灣時間換算與完整 JSON 檢視。";
      countBox.classList.add("hidden");
      schemaBar.classList.add("hidden");
      return;
    }

    labelEl.textContent = meta.label;
    slugEl.textContent = meta.physical_name;
    slugEl.classList.remove("hidden");
    descEl.textContent = meta.description || "";

    if (state.rowsPayload && state.rowsPayload.query_strategy) {
      var strat = state.rowsPayload.query_strategy;
      stratEl.textContent = STRATEGY_LABELS[strat] || strat;
      stratEl.className = "strategy-badge strategy-" + strat;
      stratEl.classList.remove("hidden");
    } else {
      stratEl.classList.add("hidden");
    }

    countBox.classList.remove("hidden");
    var exact = state.exactCounts[meta.name];
    if (exact) {
      if (exact.capped) {
        countDisp.textContent =
          "計數達上限：" +
          exact.count +
          "+ 筆（已掃 " +
          exact.pages_scanned +
          " 頁）";
      } else {
        countDisp.textContent = "精確筆數：" + exact.count + " 筆";
      }
    } else if (meta.error) {
      countDisp.textContent = "筆數讀取失敗：" + meta.error;
    } else if (meta.count_mode === "approx") {
      var sizeStr = formatBytes(meta.size_bytes);
      countDisp.textContent =
        "近似筆數：~" +
        meta.item_count +
        " 筆" +
        (sizeStr ? " (" + sizeStr + ")" : "");
    } else {
      countDisp.textContent = "精確筆數：" + meta.item_count + " 筆";
    }

    exactBtn.disabled = state.loadingExact;
    exactBtn.textContent = state.loadingExact ? "計算中..." : "精確計數";

    clearChildren(schemaBar);
    schemaBar.classList.remove("hidden");
    var ks = meta.key_schema || {};
    var keyText = "PK: " + ks.pk + " (" + ks.pk_type + ")";
    if (ks.sk) {
      keyText += " · SK: " + ks.sk + " (" + ks.sk_type + ")";
    }
    schemaBar.appendChild(el("span", { className: "chip", text: keyText }));
    if (meta.gsi) {
      var gsiText = "GSI: " + meta.gsi.name + " (" + meta.gsi.pk + (meta.gsi.sk ? " / " + meta.gsi.sk : "") + ")";
      schemaBar.appendChild(el("span", { className: "chip", text: gsiText }));
    }
    schemaBar.appendChild(
      el("span", {
        className: "chip",
        text: "TTL: " + (meta.ttl_note || (meta.has_ttl ? "已啟用" : "無")),
      })
    );
  }

  function renderFilterForm() {
    var meta = getActiveTableMeta();
    var form = byId("table-filter-form");
    var pkLabel = byId("table-pk-label");
    var pkInput = byId("table-filter-pk");
    var gsiField = byId("table-gsi-field");
    var gsiLabel = byId("table-gsi-label");
    var gsiControl = byId("table-gsi-control");

    if (!meta) {
      form.classList.add("hidden");
      return;
    }
    form.classList.remove("hidden");

    var ks = meta.key_schema || {};
    pkLabel.textContent = "PK (" + ks.pk + ")";
    pkInput.placeholder =
      ks.pk_type === "N" ? "輸入整數 " + ks.pk : "精確查詢 " + ks.pk;

    clearChildren(gsiControl);
    if (meta.gsi) {
      gsiField.classList.remove("hidden");
      gsiLabel.textContent = meta.gsi.filter_label || meta.gsi.pk;
      if (Array.isArray(meta.gsi.options) && meta.gsi.options.length > 0) {
        var sel = el("select", { id: "table-filter-gsi", name: "gsi_key" });
        if (!meta.gsi.default) {
          sel.appendChild(el("option", { value: "", text: "全部 (Scan)" }));
        }
        meta.gsi.options.forEach(function (opt) {
          var optEl = el("option", { value: opt, text: opt });
          if (meta.gsi.default && opt === meta.gsi.default) {
            optEl.selected = true;
          }
          sel.appendChild(optEl);
        });
        gsiControl.appendChild(sel);
      } else {
        gsiControl.appendChild(
          el("input", {
            type: "text",
            id: "table-filter-gsi",
            name: "gsi_key",
            placeholder: meta.gsi.filter_label || meta.gsi.pk,
          })
        );
      }
    } else {
      gsiField.classList.add("hidden");
    }
  }

  function getFilterValues() {
    var pkEl = byId("table-filter-pk");
    var gsiEl = byId("table-filter-gsi");
    var qEl = byId("table-filter-q");
    var limitEl = byId("table-filter-limit");
    return {
      pk: pkEl ? pkEl.value.trim() : "",
      gsi_key: gsiEl ? gsiEl.value.trim() : "",
      q: qEl ? qEl.value.trim() : "",
      limit: limitEl ? limitEl.value : "25",
    };
  }

  function renderCellContent(col, value) {
    if (col === "ttl") {
      var info = formatTtlTaipei(value);
      if (info) {
        var wrap = el("span", { className: "ttl-cell" }, [
          el("span", { className: "mono", text: info.formatted }),
        ]);
        if (info.expired) {
          wrap.appendChild(
            el("span", {
              className: "ttl-expired-badge",
              text: "已過期（待 AWS 清理）",
            })
          );
        }
        return wrap;
      }
    }
    if (value === null || value === undefined) {
      return el("span", { className: "null-val", text: "—" });
    }
    if (typeof value === "boolean") {
      return el("span", {
        className: "bool-pill " + (value ? "bool-true" : "bool-false"),
        text: String(value),
      });
    }
    var fullStr =
      typeof value === "object" ? JSON.stringify(value) : String(value);
    var displayStr = truncateCell(value, 90);
    return el("span", { title: fullStr, text: displayStr });
  }

  function renderRows() {
    var thead = byId("data-rows-thead");
    var tbody = byId("data-rows-tbody");
    var noteEl = byId("table-query-note");
    var pagEl = byId("table-pagination");
    var pagInfo = byId("table-pagination-info");
    var prevBtn = byId("table-prev-btn");
    var nextBtn = byId("table-next-btn");

    clearChildren(thead);
    clearChildren(tbody);

    if (state.loadingRows) {
      tbody.appendChild(
        el("tr", {}, [el("td", { className: "empty-cell", text: "載入資料列中..." })])
      );
      pagEl.classList.add("hidden");
      return;
    }

    var payload = state.rowsPayload;
    if (!payload) {
      tbody.appendChild(
        el("tr", {}, [el("td", { className: "empty-cell", text: "請從左側選擇資料表。" })])
      );
      pagEl.classList.add("hidden");
      return;
    }

    var notes = [];
    if (payload.note) {
      notes.push(payload.note);
    }
    if (payload.filter_bounded) {
      notes.push(
        "關鍵字篩選於 DynamoDB 模式採有界掃描（單次最多 3 頁），可按「下一頁」繼續往下找。"
      );
    }
    if (notes.length > 0) {
      noteEl.textContent = notes.join(" ");
      noteEl.classList.remove("hidden");
    } else {
      noteEl.classList.add("hidden");
    }

    var cols = Array.isArray(payload.summary_columns) ? payload.summary_columns : [];
    var headerRow = el(
      "tr",
      {},
      cols.map(function (col) {
        return el("th", { text: col });
      })
    );
    thead.appendChild(headerRow);

    var items = Array.isArray(payload.items) ? payload.items : [];
    if (items.length === 0) {
      tbody.appendChild(
        el("tr", {}, [
          el("td", {
            colspan: String(Math.max(1, cols.length)),
            className: "empty-cell",
            text: "查無符合條件的資料列。",
          }),
        ])
      );
    } else {
      items.forEach(function (item, idx) {
        var isSel = state.selectedRowIdx === idx;
        var cells = cols.map(function (col) {
          var tdClass = col === "ttl" || col === "ts" || col === "timestamp" || col === "published_at" || col === "created_at" ? "mono-cell" : "";
          return el("td", { className: tdClass }, [renderCellContent(col, item[col])]);
        });
        var tr = el(
          "tr",
          {
            className: isSel ? "selected" : "",
            dataset: { rowIdx: String(idx) },
            onClick: function () {
              openDrawer(idx, item);
            },
          },
          cells
        );
        tbody.appendChild(tr);
      });
    }

    pagEl.classList.remove("hidden");
    var pageNum = state.cursorStack.length + 1;
    pagInfo.textContent =
      "第 " +
      pageNum +
      " 頁 · 本頁 " +
      payload.count +
      " 筆（已掃描 " +
      payload.scanned_count +
      " 筆 · 上限 " +
      payload.limit +
      "）";
    prevBtn.disabled = state.cursorStack.length === 0;
    nextBtn.disabled = !payload.has_more || !payload.next_cursor;
  }

  function syncSelectedRowHighlight() {
    var rows = byId("data-rows-tbody").querySelectorAll("tr[data-row-idx]");
    rows.forEach(function (r) {
      if (state.selectedRowIdx !== null && Number(r.dataset.rowIdx) === state.selectedRowIdx) {
        r.classList.add("selected");
      } else {
        r.classList.remove("selected");
      }
    });
  }

  function openDrawer(idx, item) {
    state.selectedRowIdx = idx;
    state.selectedRowData = item;
    syncSelectedRowHighlight();

    var drawer = byId("table-json-drawer");
    var split = byId("tables-content-split");
    var titleEl = byId("json-drawer-title");
    var subEl = byId("json-drawer-sub");
    var ttlBanner = byId("json-ttl-banner");
    var preEl = byId("json-pre");
    var jumpBtn = byId("json-jump-trace-btn");

    drawer.classList.remove("hidden");
    split.classList.add("drawer-open");

    var meta = getActiveTableMeta();
    titleEl.textContent = (meta ? meta.name : "Row") + " · #" + (idx + 1);
    var pkVal = meta && meta.key_schema ? item[meta.key_schema.pk] : "";
    subEl.textContent =
      meta && meta.key_schema ? meta.key_schema.pk + "=" + String(pkVal) : "";

    clearChildren(ttlBanner);
    var ttlInfo = formatTtlTaipei(item.ttl);
    if (ttlInfo) {
      ttlBanner.classList.remove("hidden");
      ttlBanner.appendChild(
        el("span", { text: "TTL 到期時間：" + ttlInfo.formatted + " (raw=" + ttlInfo.raw + ")" })
      );
      if (ttlInfo.expired) {
        ttlBanner.appendChild(
          el("span", {
            className: "ttl-expired-badge",
            text: "已過期（待 AWS 清理）",
          })
        );
      }
    } else {
      ttlBanner.classList.add("hidden");
    }

    if (
      state.activeTableName === "traces" &&
      item.trace_id &&
      typeof state.onOpenTrace === "function"
    ) {
      jumpBtn.classList.remove("hidden");
    } else {
      jumpBtn.classList.add("hidden");
    }

    preEl.textContent = JSON.stringify(item, null, 2);
  }

  function closeDrawer() {
    state.selectedRowIdx = null;
    state.selectedRowData = null;
    var drawer = byId("table-json-drawer");
    var split = byId("tables-content-split");
    if (drawer) {
      drawer.classList.add("hidden");
    }
    if (split) {
      split.classList.remove("drawer-open");
    }
    syncSelectedRowHighlight();
  }

  function fetchRows(cursor) {
    if (!state.activeTableName) {
      return;
    }
    state.loadingRows = true;
    state.currentCursor = cursor || null;
    closeDrawer();
    setErrorBanner(null);
    renderRows();

    var filters = getFilterValues();
    var params = new URLSearchParams();
    params.set("limit", filters.limit || "25");
    if (filters.pk) {
      params.set("pk", filters.pk);
    }
    if (filters.gsi_key) {
      params.set("gsi_key", filters.gsi_key);
    }
    if (filters.q) {
      params.set("q", filters.q);
    }
    if (cursor) {
      params.set("cursor", cursor);
    }

    var targetTable = state.activeTableName;
    fetch("/api/tables/" + encodeURIComponent(targetTable) + "/rows?" + params.toString(), {
      headers: { Accept: "application/json" },
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () {
              return { detail: "HTTP " + resp.status };
            })
            .then(function (errBody) {
              throw new Error(errBody.detail || "HTTP " + resp.status);
            });
        }
        return resp.json();
      })
      .then(function (payload) {
        if (state.activeTableName !== targetTable) {
          return;
        }
        state.loadingRows = false;
        state.rowsPayload = payload;
        renderTableHeader();
        renderRows();
      })
      .catch(function (err) {
        if (state.activeTableName !== targetTable) {
          return;
        }
        state.loadingRows = false;
        state.rowsPayload = null;
        setErrorBanner("載入資料列失敗：" + err.message);
        renderRows();
      });
  }

  function fetchExactCount() {
    if (!state.activeTableName || state.loadingExact) {
      return;
    }
    var targetTable = state.activeTableName;
    state.loadingExact = true;
    setErrorBanner(null);
    renderTableHeader();

    fetch("/api/tables/" + encodeURIComponent(targetTable) + "/count", {
      headers: { Accept: "application/json" },
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () {
              return { detail: "HTTP " + resp.status };
            })
            .then(function (errBody) {
              throw new Error(errBody.detail || "HTTP " + resp.status);
            });
        }
        return resp.json();
      })
      .then(function (payload) {
        state.loadingExact = false;
        state.exactCounts[targetTable] = payload;
        renderTableList();
        renderTableHeader();
      })
      .catch(function (err) {
        state.loadingExact = false;
        setErrorBanner("精確計數失敗：" + err.message);
        renderTableHeader();
      });
  }

  function selectTable(tableName, notifyHash) {
    var exists = state.tables.some(function (t) {
      return t.name === tableName;
    });
    if (!exists) {
      return;
    }
    state.activeTableName = tableName;
    state.rowsPayload = null;
    state.cursorStack = [];
    state.currentCursor = null;
    closeDrawer();

    var pkEl = byId("table-filter-pk");
    var qEl = byId("table-filter-q");
    if (pkEl) {
      pkEl.value = "";
    }
    if (qEl) {
      qEl.value = "";
    }

    renderTableList();
    renderTableHeader();
    renderFilterForm();

    if (notifyHash && typeof state.onTableChange === "function") {
      state.onTableChange(tableName);
    }

    fetchRows(null);
  }

  function fetchTableList(preferredTable) {
    state.loadingList = true;
    setErrorBanner(null);
    renderTableList();

    fetch("/api/tables", { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) {
          return resp
            .json()
            .catch(function () {
              return { detail: "HTTP " + resp.status };
            })
            .then(function (errBody) {
              throw new Error(errBody.detail || "HTTP " + resp.status);
            });
        }
        return resp.json();
      })
      .then(function (payload) {
        state.loadingList = false;
        state.loadedOnce = true;
        state.backend = payload.backend;
        state.countMode = payload.count_mode;
        state.countNote = payload.count_note || "";
        state.tables = Array.isArray(payload.tables) ? payload.tables : [];
        renderTableList();

        var target =
          preferredTable ||
          state.pendingTableName ||
          state.activeTableName ||
          (state.tables[0] ? state.tables[0].name : null);
        state.pendingTableName = null;

        if (target) {
          var found = state.tables.some(function (t) {
            return t.name === target;
          });
          if (!found && state.tables[0]) {
            target = state.tables[0].name;
          }
          selectTable(target, false);
        }
      })
      .catch(function (err) {
        state.loadingList = false;
        setErrorBanner("無法載入資料表總覽：" + err.message);
        renderTableList();
      });
  }

  function bindEvents() {
    if (state.initialized) {
      return;
    }
    state.initialized = true;

    byId("tables-refresh-list-btn").addEventListener("click", function () {
      state.exactCounts = Object.create(null);
      fetchTableList(state.activeTableName);
    });

    byId("tables-retry-btn").addEventListener("click", function () {
      if (!state.loadedOnce) {
        fetchTableList(state.pendingTableName || state.activeTableName);
      } else if (state.activeTableName) {
        fetchRows(state.currentCursor);
      }
    });

    byId("table-exact-count-btn").addEventListener("click", fetchExactCount);

    byId("table-filter-form").addEventListener("submit", function (evt) {
      evt.preventDefault();
      state.cursorStack = [];
      fetchRows(null);
    });

    byId("table-filter-reset-btn").addEventListener("click", function () {
      var pkEl = byId("table-filter-pk");
      var qEl = byId("table-filter-q");
      var limitEl = byId("table-filter-limit");
      if (pkEl) {
        pkEl.value = "";
      }
      if (qEl) {
        qEl.value = "";
      }
      if (limitEl) {
        limitEl.value = "25";
      }
      renderFilterForm();
      state.cursorStack = [];
      fetchRows(null);
    });

    byId("table-prev-btn").addEventListener("click", function () {
      if (state.cursorStack.length === 0) {
        return;
      }
      var prevCursor = state.cursorStack.pop();
      fetchRows(prevCursor);
    });

    byId("table-next-btn").addEventListener("click", function () {
      if (!state.rowsPayload || !state.rowsPayload.next_cursor) {
        return;
      }
      state.cursorStack.push(state.currentCursor);
      fetchRows(state.rowsPayload.next_cursor);
    });

    byId("json-close-btn").addEventListener("click", closeDrawer);

    byId("json-copy-btn").addEventListener("click", function () {
      var feedback = byId("json-copy-feedback");
      if (!state.selectedRowData) {
        return;
      }
      var text = JSON.stringify(state.selectedRowData, null, 2);

      function showFeedback(msg, isErr) {
        feedback.textContent = msg;
        feedback.className = "copy-feedback" + (isErr ? " copy-feedback-error" : "");
        window.setTimeout(function () {
          feedback.classList.add("hidden");
        }, 2200);
      }

      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard
          .writeText(text)
          .then(function () {
            showFeedback("已複製", false);
          })
          .catch(function () {
            showFeedback("複製失敗，請手動選取複製", true);
          });
      } else {
        showFeedback("此瀏覽器不支援自動複製", true);
      }
    });

    byId("json-jump-trace-btn").addEventListener("click", function () {
      if (
        state.selectedRowData &&
        state.selectedRowData.trace_id &&
        typeof state.onOpenTrace === "function"
      ) {
        state.onOpenTrace(
          String(state.selectedRowData.trace_id),
          state.selectedRowData.chat_id ? String(state.selectedRowData.chat_id) : null
        );
      }
    });
  }

  root.DataTableExplorer = {
    formatTtlTaipei: formatTtlTaipei,
    truncateCell: truncateCell,
    formatBytes: formatBytes,
    configure: function (opts) {
      if (opts && typeof opts.onTableChange === "function") {
        state.onTableChange = opts.onTableChange;
      }
      if (opts && typeof opts.onOpenTrace === "function") {
        state.onOpenTrace = opts.onOpenTrace;
      }
    },
    activate: function (tableName) {
      bindEvents();
      if (!state.loadedOnce) {
        state.pendingTableName = tableName || null;
        fetchTableList(tableName || null);
      } else if (tableName && tableName !== state.activeTableName) {
        selectTable(tableName, false);
      }
    },
    closeDrawer: closeDrawer,
    isDrawerOpen: function () {
      return state.selectedRowData !== null;
    },
  };
})(typeof window !== "undefined" ? window : globalThis);
