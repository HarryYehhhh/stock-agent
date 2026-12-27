/* Read-only Workflow & Trace Dashboard controller.
 * Security rule: NEVER assign dynamic or static markup via innerHTML /
 * outerHTML / insertAdjacentHTML. Build all DOM nodes with createElement /
 * createElementNS and textContent.
 */
(function () {
  "use strict";

  var SVG_NS = "http://www.w3.org/2000/svg";
  var BP = window.WorkflowBlueprints;

  var TASK_LABELS = {
    market_summary: "每日新聞摘要",
    agent: "Agent 問答",
    earnings_reminder: "財報提醒",
  };

  var STATE_LABELS = {
    success: "成功執行",
    early_stop: "早停 / 快取命中",
    error: "錯誤 / 降級",
    skipped: "未執行",
  };

  var state = {
    meta: null,
    offline: false,
    activeView: "workflows",
    activeTask: "market_summary",
    selectedNodeId: null,
    traces: [],
    selectedTraceSummary: null,
    selectedTraceDetail: null,
    nodeStates: {},
    loadingTraces: false,
    loadingDetail: false,
  };

  function byId(id) {
    return document.getElementById(id);
  }

  function clearChildren(node) {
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

  function svgEl(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        node.setAttribute(k, String(attrs[k]));
      });
    }
    return node;
  }

  function getWorkflow(taskId) {
    return BP.WORKFLOWS[taskId] || BP.WORKFLOWS.market_summary;
  }

  function getOrderedNodeIds(taskId) {
    var wf = getWorkflow(taskId);
    var ids = [];
    wf.stages.forEach(function (stage) {
      stage.nodes.forEach(function (nid) {
        ids.push(nid);
      });
    });
    return ids;
  }

  function setOfflineMode(isOffline, message) {
    state.offline = isOffline;
    var banner = byId("offline-banner");
    var msgEl = byId("offline-message");
    var envBadge = byId("env-badge");
    if (isOffline) {
      msgEl.textContent =
        message ||
        "目前為離線純藍圖模式（API 不可達），仍可自由檢視三大任務流程與節點說明。";
      banner.classList.remove("hidden");
      envBadge.className = "env-badge env-offline";
      envBadge.textContent = "OFFLINE · 純藍圖模式";
    } else {
      banner.classList.add("hidden");
    }
  }

  function renderTabs() {
    var container = byId("task-tabs");
    clearChildren(container);
    BP.TASK_ORDER.forEach(function (taskId) {
      var wf = BP.WORKFLOWS[taskId];
      var isActive = taskId === state.activeTask;
      var btn = el(
        "button",
        {
          type: "button",
          role: "tab",
          "aria-selected": isActive ? "true" : "false",
          className: "task-tab" + (isActive ? " active" : ""),
          onClick: function () {
            switchTask(taskId, true);
          },
        },
        [
          el("span", { text: wf.label }),
          el("span", {
            className: "task-tab-badge",
            text: wf.chatId || "user",
          }),
        ]
      );
      container.appendChild(btn);
    });
  }

  function switchTask(taskId, syncFilter) {
    if (!BP.WORKFLOWS[taskId]) {
      return;
    }
    state.activeTask = taskId;
    var ordered = getOrderedNodeIds(taskId);
    if (!state.selectedNodeId || ordered.indexOf(state.selectedNodeId) === -1) {
      state.selectedNodeId = ordered[0] || null;
    }
    recomputeNodeStates();
    renderTabs();
    renderWorkflow();
    renderInspector();

    if (syncFilter) {
      var taskSelect = byId("filter-task");
      if (taskSelect && taskSelect.value !== "all" && taskSelect.value !== taskId) {
        taskSelect.value = taskId;
        populateOutcomeOptions();
        if (!state.offline) {
          fetchTraces();
        }
      }
    }
  }

  function recomputeNodeStates() {
    if (
      state.selectedTraceDetail &&
      state.selectedTraceDetail.task === state.activeTask
    ) {
      state.nodeStates = BP.evaluateTracePath(
        state.activeTask,
        state.selectedTraceDetail
      );
    } else {
      state.nodeStates = {};
    }
  }

  function findNodeToolsInTrace(node, trace) {
    if (!trace || !node || !Array.isArray(node.toolNames) || node.toolNames.length === 0) {
      return [];
    }
    var allowed = Object.create(null);
    node.toolNames.forEach(function (name) {
      allowed[name] = true;
    });
    return (trace.tools || []).filter(function (t) {
      return t && allowed[t.name];
    });
  }

  function renderActiveTraceStrip() {
    var strip = byId("active-trace-strip");
    var clearBtn = byId("clear-trace-btn");
    var detail = state.selectedTraceDetail;
    if (!detail) {
      strip.classList.add("hidden");
      clearBtn.classList.add("hidden");
      return;
    }
    strip.classList.remove("hidden");
    clearBtn.classList.remove("hidden");
    byId("strip-trace-id").textContent = detail.trace_id;
    var outcomeEl = byId("strip-outcome");
    outcomeEl.textContent = detail.outcome;
    outcomeEl.className = "outcome-badge outcome-" + BP.classifyOutcomeTone(detail.outcome);
    var llmStr = detail.llm_ms === null || detail.llm_ms === undefined ? "-" : detail.llm_ms + "ms";
    byId("strip-meta").textContent =
      (TASK_LABELS[detail.task] || detail.task) +
      " · chat_id=" +
      detail.chat_id +
      " · " +
      detail.ts_taipei +
      " · total " +
      detail.total_ms +
      "ms / LLM " +
      llmStr;
  }

  function renderWorkflow() {
    var wf = getWorkflow(state.activeTask);
    byId("workflow-title").textContent = wf.label;
    byId("workflow-subtitle").textContent = wf.subtitle;
    renderActiveTraceStrip();

    var track = byId("stages-track");
    clearChildren(track);

    var detail =
      state.selectedTraceDetail && state.selectedTraceDetail.task === state.activeTask
        ? state.selectedTraceDetail
        : null;

    wf.stages.forEach(function (stage) {
      var col = el("div", { className: "stage-column" }, [
        el("div", { className: "stage-column-header" }, [
          el("div", { className: "stage-title", text: stage.title }),
          el("div", { className: "stage-sub", text: stage.sub }),
        ]),
      ]);

      stage.nodes.forEach(function (nodeId) {
        var node = wf.nodes[nodeId];
        var nodeState = state.nodeStates[nodeId] || null;
        var classes = ["node-card"];
        if (nodeState) {
          classes.push("state-" + nodeState);
        }
        if (nodeId === state.selectedNodeId) {
          classes.push("selected");
        }

        var tags = [];
        if (!node.writesTrace) {
          tags.push(el("span", { className: "mini-tag mini-tag-notrace", text: "不寫 Trace" }));
        }
        if (node.toolNames && node.toolNames.length > 0) {
          tags.push(
            el("span", {
              className: "mini-tag",
              text:
                node.toolNames.length === 1
                  ? node.toolNames[0]
                  : node.toolNames.length + " tools",
            })
          );
        }

        var cardChildren = [
          el("div", { className: "node-card-top" }, [
            el("span", { className: "node-card-title", text: node.title }),
            el("span", {
              className: "node-status-dot",
              title: nodeState ? STATE_LABELS[nodeState] : "藍圖節點",
            }),
          ]),
          el("div", { className: "node-card-code", text: node.func }),
        ];

        if (tags.length > 0) {
          cardChildren.push(el("div", { className: "node-card-tags" }, tags));
        }

        if (detail && nodeState) {
          var matchedTools = findNodeToolsInTrace(node, detail);
          var chipText = STATE_LABELS[nodeState] || nodeState;
          if (matchedTools.length > 0) {
            var totalDur = matchedTools.reduce(function (acc, t) {
              return acc + Number(t.duration_ms || 0);
            }, 0);
            chipText += " · " + totalDur + "ms";
          } else if (nodeId === "ag_groq_loop" || nodeId === "ms_groq_synthesize") {
            if (detail.llm_ms !== null && detail.llm_ms !== undefined && nodeState !== "skipped") {
              chipText += " · LLM " + detail.llm_ms + "ms";
            }
          }
          cardChildren.push(el("div", { className: "node-trace-chip", text: chipText }));
        }

        var card = el(
          "button",
          {
            type: "button",
            className: classes.join(" "),
            dataset: { nodeId: nodeId },
            onClick: function () {
              state.selectedNodeId = nodeId;
              renderWorkflow();
              renderInspector();
            },
          },
          cardChildren
        );

        col.appendChild(card);
      });

      track.appendChild(col);
    });

    window.requestAnimationFrame(drawEdges);
  }

  function edgeStateFor(fromId, toId) {
    if (!state.nodeStates || Object.keys(state.nodeStates).length === 0) {
      return null;
    }
    var sFrom = state.nodeStates[fromId];
    var sTo = state.nodeStates[toId];
    if (!sFrom || !sTo || sFrom === "skipped" || sTo === "skipped") {
      return "skipped";
    }
    if (sTo === "error" || sFrom === "error") {
      return "error";
    }
    if (sTo === "early_stop" || sFrom === "early_stop") {
      return "early_stop";
    }
    return "success";
  }

  function drawEdges() {
    var viewport = byId("diagram-viewport");
    var svg = byId("flow-edges");
    if (!viewport || !svg) {
      return;
    }
    var wf = getWorkflow(state.activeTask);
    clearChildren(svg);

    var width = Math.max(viewport.scrollWidth, viewport.clientWidth);
    var height = Math.max(viewport.scrollHeight, viewport.clientHeight);
    svg.setAttribute("width", String(width));
    svg.setAttribute("height", String(height));
    svg.setAttribute("viewBox", "0 0 " + width + " " + height);

    var defs = svgEl("defs");
    var markerColors = {
      default: "#64748b",
      success: "#22c55e",
      early_stop: "#f59e0b",
      error: "#f87171",
      skipped: "#334155",
    };
    Object.keys(markerColors).forEach(function (key) {
      var marker = svgEl("marker", {
        id: "arrow-" + key,
        viewBox: "0 0 10 10",
        refX: "8",
        refY: "5",
        markerWidth: "6",
        markerHeight: "6",
        orient: "auto-start-reverse",
      });
      marker.appendChild(
        svgEl("path", {
          d: "M 0 1 L 10 5 L 0 9 z",
          fill: markerColors[key],
        })
      );
      defs.appendChild(marker);
    });
    svg.appendChild(defs);

    var vpRect = viewport.getBoundingClientRect();
    var scrollLeft = viewport.scrollLeft;
    var scrollTop = viewport.scrollTop;

    // Map each nodeId -> stage column index so cross-stage skip edges can route
    // around intermediate columns instead of cutting across cards.
    var nodeColIdx = Object.create(null);
    wf.stages.forEach(function (st, idx) {
      st.nodes.forEach(function (nid) {
        nodeColIdx[nid] = idx;
      });
    });

    // Compute bottom of all stage columns for clean skip-column bypass routing.
    var maxColBottom = 0;
    var stageCols = viewport.querySelectorAll(".stage-column");
    stageCols.forEach(function (colEl) {
      var cr = colEl.getBoundingClientRect();
      var bottom = cr.bottom - vpRect.top + scrollTop;
      if (bottom > maxColBottom) {
        maxColBottom = bottom;
      }
    });
    var skipLaneIndex = 0;

    wf.edges.forEach(function (edge) {
      var fromEl = viewport.querySelector('[data-node-id="' + edge.from + '"]');
      var toEl = viewport.querySelector('[data-node-id="' + edge.to + '"]');
      if (!fromEl || !toEl) {
        return;
      }
      var r1 = fromEl.getBoundingClientRect();
      var r2 = toEl.getBoundingClientRect();

      var x1 = r1.left - vpRect.left + scrollLeft;
      var y1 = r1.top - vpRect.top + scrollTop;
      var x2 = r2.left - vpRect.left + scrollLeft;
      var y2 = r2.top - vpRect.top + scrollTop;

      var colFrom = nodeColIdx[edge.from];
      var colTo = nodeColIdx[edge.to];
      var sameColumn = colFrom === colTo || Math.abs(x1 - x2) < 40;
      var skipsColumns =
        typeof colFrom === "number" &&
        typeof colTo === "number" &&
        Math.abs(colTo - colFrom) > 1;
      var pathD;

      if (sameColumn) {
        if (y2 > y1) {
          var sx = x1 + r1.width / 2;
          var sy = y1 + r1.height;
          var tx = x2 + r2.width / 2;
          var ty = y2 - 2;
          pathD = "M " + sx + " " + sy + " L " + tx + " " + ty;
        } else {
          // Loop-back upward edge (e.g. tool_exec -> groq_loop)
          var bx1 = x1 + r1.width;
          var by1 = y1 + r1.height / 2;
          var bx2 = x2 + r2.width;
          var by2 = y2 + r2.height / 2;
          var bulgeX = Math.max(bx1, bx2) + 18;
          pathD =
            "M " +
            bx1 +
            " " +
            by1 +
            " C " +
            bulgeX +
            " " +
            by1 +
            ", " +
            bulgeX +
            " " +
            by2 +
            ", " +
            bx2 +
            " " +
            by2;
        }
      } else if (skipsColumns) {
        // Route cross-column bypass edges cleanly below intermediate stage columns
        var gutterY = maxColBottom + 12 + skipLaneIndex * 12;
        skipLaneIndex += 1;
        var outX = x1 + r1.width * 0.55;
        var outY = y1 + r1.height;
        var inX = x2 + r2.width * 0.45;
        var inY = y2 + r2.height + 2;
        var radius = 12;
        var dir = inX >= outX ? 1 : -1;
        pathD =
          "M " +
          outX +
          " " +
          outY +
          " L " +
          outX +
          " " +
          (gutterY - radius) +
          " Q " +
          outX +
          " " +
          gutterY +
          ", " +
          (outX + dir * radius) +
          " " +
          gutterY +
          " L " +
          (inX - dir * radius) +
          " " +
          gutterY +
          " Q " +
          inX +
          " " +
          gutterY +
          ", " +
          inX +
          " " +
          (gutterY - radius) +
          " L " +
          inX +
          " " +
          inY;
      } else {
        var startX = x1 + r1.width;
        var startY = y1 + r1.height / 2;
        var endX = x2 - 2;
        var endY = y2 + r2.height / 2;
        var dx = Math.max(18, Math.abs(endX - startX) * 0.45);
        pathD =
          "M " +
          startX +
          " " +
          startY +
          " C " +
          (startX + dx) +
          " " +
          startY +
          ", " +
          (endX - dx) +
          " " +
          endY +
          ", " +
          endX +
          " " +
          endY;
      }

      var eState = edgeStateFor(edge.from, edge.to);
      var classes = ["flow-edge-path"];
      if (edge.dashed) {
        classes.push("edge-dashed");
      }
      if (eState) {
        classes.push("edge-" + eState);
      }

      var markerKey = eState || "default";
      svg.appendChild(
        svgEl("path", {
          d: pathD,
          class: classes.join(" "),
          "marker-end": "url(#arrow-" + markerKey + ")",
        })
      );
    });
  }

  function addMetaRow(dl, label, contentNode) {
    var row = el("div", { className: "meta-row" }, [
      el("dt", { text: label }),
      el("dd", {}, Array.isArray(contentNode) ? contentNode : [contentNode]),
    ]);
    dl.appendChild(row);
  }

  function renderInspector() {
    var wf = getWorkflow(state.activeTask);
    var node = wf.nodes[state.selectedNodeId];
    var stageEl = byId("inspector-stage");
    var statusEl = byId("inspector-status");
    var titleEl = byId("inspector-title");
    var summaryEl = byId("inspector-summary");
    var traceBox = byId("inspector-trace-box");
    var traceContent = byId("inspector-trace-content");
    var metaEl = byId("inspector-meta");

    clearChildren(metaEl);
    clearChildren(traceContent);

    if (!node) {
      stageEl.textContent = "";
      statusEl.classList.add("hidden");
      titleEl.textContent = "點擊任一流程節點";
      summaryEl.textContent =
        "點選左側流程圖節點即可查看對應原始碼、排程、資料表、外部 API 與早停／錯誤分支。";
      traceBox.classList.add("hidden");
      return;
    }

    stageEl.textContent = node.stage;
    titleEl.textContent = node.title;
    summaryEl.textContent = node.summary;

    var detail =
      state.selectedTraceDetail && state.selectedTraceDetail.task === state.activeTask
        ? state.selectedTraceDetail
        : null;
    var nodeState = state.nodeStates[node.id] || null;

    if (detail && nodeState) {
      statusEl.classList.remove("hidden");
      statusEl.className = "node-status-pill state-" + nodeState;
      statusEl.textContent = STATE_LABELS[nodeState] || nodeState;

      traceBox.classList.remove("hidden");
      var matchedTools = findNodeToolsInTrace(node, detail);
      if (matchedTools.length > 0) {
        matchedTools.forEach(function (t) {
          var entry = el("div", { className: "inspector-trace-entry" }, [
            el("div", {}, [
              el("code", {
                text:
                  t.name +
                  " · " +
                  (t.ok ? "ok" : "FAIL") +
                  " · " +
                  (t.duration_ms !== undefined ? t.duration_ms + "ms" : "-"),
              }),
            ]),
          ]);
          if (t.summary_preview) {
            entry.appendChild(el("div", { text: t.summary_preview }));
          }
          if (t.date_range) {
            entry.appendChild(el("div", { text: "date_range: " + t.date_range }));
          }
          if (t.error) {
            entry.appendChild(
              el("div", {
                className: "tool-detail-line is-error",
                text: "error: " + t.error,
              })
            );
          }
          traceContent.appendChild(entry);
        });
      } else {
        traceContent.appendChild(
          el("div", {
            className: "inspector-trace-entry",
            text:
              "此節點在 Trace " +
              detail.trace_id +
              " 中的判定狀態為「" +
              (STATE_LABELS[nodeState] || nodeState) +
              "」（outcome=" +
              detail.outcome +
              "）。",
          })
        );
      }
    } else {
      statusEl.classList.add("hidden");
      traceBox.classList.add("hidden");
    }

    addMetaRow(metaEl, "原始碼與函式", [
      el("code", { text: node.file }),
      el("div", { text: node.func }),
    ]);
    addMetaRow(metaEl, "觸發／排程", el("span", { text: node.schedule }));
    addMetaRow(
      metaEl,
      "資料表與資源",
      el(
        "div",
        { className: "chip-list" },
        node.tables.map(function (t) {
          return el("span", { className: "chip", text: t });
        })
      )
    );
    addMetaRow(
      metaEl,
      "外部 API",
      el(
        "div",
        { className: "chip-list" },
        node.apis.map(function (a) {
          return el("span", { className: "chip", text: a });
        })
      )
    );
    addMetaRow(metaEl, "快取／早停／降級條件", el("span", { text: node.cacheOrEarlyStop }));
    addMetaRow(
      metaEl,
      "可能 Outcome",
      el(
        "div",
        { className: "chip-list" },
        node.outcomes.map(function (o) {
          return el("span", { className: "chip", text: o });
        })
      )
    );
  }

  function populateOutcomeOptions() {
    var select = byId("filter-outcome");
    var currentVal = select.value;
    var selectedTask = byId("filter-task").value;

    clearChildren(select);
    select.appendChild(el("option", { value: "", text: "全部 Outcome" }));

    var outcomeSet = Object.create(null);
    var outcomes = [];
    var tasks = (state.meta && state.meta.tasks) || [];
    tasks.forEach(function (t) {
      if (selectedTask === "all" || t.id === selectedTask) {
        (t.outcomes || []).forEach(function (o) {
          if (!outcomeSet[o]) {
            outcomeSet[o] = true;
            outcomes.push(o);
          }
        });
      }
    });

    outcomes.forEach(function (o) {
      select.appendChild(el("option", { value: o, text: o }));
    });

    if (currentVal && outcomeSet[currentVal]) {
      select.value = currentVal;
    } else {
      select.value = "";
    }
  }

  function renderMeta(meta) {
    state.meta = meta;
    setOfflineMode(false);
    var envBadge = byId("env-badge");
    var roPill = byId("readonly-pill");

    if (meta.backend === "dynamodb") {
      envBadge.className = "env-badge env-dynamodb";
      envBadge.textContent = "AWS DynamoDB · 唯讀";
      envBadge.title = meta.storage_label;
    } else {
      envBadge.className = "env-badge env-local";
      envBadge.textContent = "LOCAL SQLite";
      envBadge.title = meta.storage_label;
    }

    if (meta.read_only_enforced) {
      roPill.className = "readonly-pill enforced";
      roPill.textContent = "READ-ONLY GUARD ON";
      roPill.title = "DASHBOARD_READ_ONLY=1 已啟用，所有非觀測端點一律回傳 403";
    } else {
      roPill.className = "readonly-pill";
      roPill.textContent = "READ-ONLY API";
      roPill.title = "所有 /api/* 端點皆為純唯讀查詢";
    }

    populateOutcomeOptions();
  }

  function renderTraceTable(payload) {
    var tbody = byId("trace-tbody");
    var footer = byId("table-footer");
    var statsLine = byId("trace-stats-line");
    clearChildren(tbody);

    var traces = (payload && payload.traces) || [];
    state.traces = traces;

    if (payload) {
      var storageText = state.meta ? state.meta.storage_label : payload.backend;
      statsLine.textContent =
        "顯示 " +
        payload.count +
        " 筆（上限 " +
        payload.limit +
        "，查詢抓取 " +
        payload.fetched +
        " 筆 · " +
        storageText +
        "）";
    }

    if (payload && payload.truncated) {
      footer.classList.remove("hidden");
      footer.textContent =
        "提示：結果已達查詢上限（limit=" +
        payload.limit +
        " / fetch=" +
        payload.fetched +
        "），可透過起始日期或 Chat ID 縮小範圍。";
    } else {
      footer.classList.add("hidden");
    }

    if (traces.length === 0) {
      tbody.appendChild(
        el("tr", {}, [
          el("td", {
            colspan: "8",
            className: "empty-cell",
            text: "查無符合條件的 Trace 紀錄。",
          }),
        ])
      );
      return;
    }

    var selectedId = state.selectedTraceDetail ? state.selectedTraceDetail.trace_id : null;

    traces.forEach(function (t) {
      var isSel = selectedId && selectedId === t.trace_id;
      var llmPart = t.llm_ms === null || t.llm_ms === undefined ? "-" : t.llm_ms + "ms";
      var usage = BP.normalizeUsage(t.usage);
      var tokenText = usage.prompt_tokens + " / " + usage.completion_tokens;

      var tr = el(
        "tr",
        {
          className: isSel ? "selected" : "",
          dataset: { traceId: t.trace_id },
          onClick: function () {
            selectTrace(t);
          },
        },
        [
          el("td", {
            className: "mono",
            title: t.ts_taipei,
            text: BP.formatCompactTaipeiTs(t.ts_taipei),
          }),
          el("td", {}, [
            el("span", {
              className: "task-pill task-pill-" + t.task,
              text: TASK_LABELS[t.task] || t.task,
            }),
          ]),
          el("td", {}, [
            el("span", {
              className: "outcome-badge outcome-" + BP.classifyOutcomeTone(t.outcome),
              text: t.outcome,
            }),
          ]),
          el("td", { className: "mono trace-chat-cell", title: t.chat_id, text: t.chat_id }),
          el("td", { className: "num", text: t.total_ms + " / " + llmPart }),
          el("td", { className: "num", text: tokenText }),
          el("td", { className: "num", text: String(t.tool_count) }),
          el("td", {
            className: "trace-msg-cell",
            title: t.user_message,
            text: t.user_message_preview,
          }),
        ]
      );
      tbody.appendChild(tr);
    });
  }

  function renderReceipt() {
    var emptyEl = byId("receipt-empty");
    var bodyEl = byId("receipt-body");
    var detail = state.selectedTraceDetail;

    clearChildren(bodyEl);

    if (!detail) {
      emptyEl.classList.remove("hidden");
      bodyEl.classList.add("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    bodyEl.classList.remove("hidden");

    var copyFeedback = el("span", { className: "copy-feedback hidden", text: "" });
    var cliCmd =
      "PYTHONPATH=src uv run python -m agent.trace show " +
      BP.shellQuote(detail.trace_id) +
      " --chat-id " +
      BP.shellQuote(detail.chat_id);

    function showCopyStatus(msg, isError) {
      copyFeedback.textContent = msg;
      copyFeedback.className = "copy-feedback" + (isError ? " copy-feedback-error" : "");
      window.setTimeout(function () {
        copyFeedback.classList.add("hidden");
      }, 2200);
    }

    var copyBtn = el("button", {
      type: "button",
      className: "btn btn-sm",
      text: "複製 CLI 指令",
      title: cliCmd,
      onClick: function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard
            .writeText(cliCmd)
            .then(function () {
              showCopyStatus("已複製！", false);
            })
            .catch(function () {
              showCopyStatus("複製失敗，請從工具提示手動複製", true);
            });
        } else {
          showCopyStatus("此瀏覽器環境不支援自動複製", true);
        }
      },
    });

    bodyEl.appendChild(
      el("div", { className: "receipt-top" }, [
        el("div", {}, [
          el("div", { className: "receipt-id-line" }, [
            el("h3", { text: "Trace " + detail.trace_id }),
            el("span", {
              className: "task-pill task-pill-" + detail.task,
              text: TASK_LABELS[detail.task] || detail.task,
            }),
            el("span", {
              className: "outcome-badge outcome-" + BP.classifyOutcomeTone(detail.outcome),
              text: detail.outcome,
            }),
          ]),
          el("div", {
            className: "receipt-time-line",
            text: detail.ts_taipei + " · chat_id=" + detail.chat_id,
          }),
        ]),
        el("div", {}, [copyBtn, copyFeedback]),
      ])
    );

    var usage = BP.normalizeUsage(detail.usage);
    var llmStr =
      detail.llm_ms === null || detail.llm_ms === undefined ? "-" : detail.llm_ms + "ms";

    var kpis = [
      { label: "Total Latency", value: detail.total_ms + "ms" },
      { label: "LLM Latency", value: llmStr },
      {
        label: "Tokens (in/out)",
        value: usage.prompt_tokens + " / " + usage.completion_tokens,
      },
      { label: "Total Tokens", value: String(usage.total_tokens) },
      { label: "Iterations", value: String(detail.iterations || 0) },
      { label: "Model", value: detail.model || "-" },
    ];
    bodyEl.appendChild(
      el(
        "div",
        { className: "kpi-grid" },
        kpis.map(function (k) {
          return el("div", { className: "kpi-card" }, [
            el("div", { className: "kpi-label", text: k.label }),
            el("div", { className: "kpi-value", text: k.value }),
          ]);
        })
      )
    );

    // [User]
    bodyEl.appendChild(
      el("div", { className: "receipt-section" }, [
        el("h4", { text: "Input / Task Trigger" }),
        el("div", { className: "receipt-box", text: detail.user_message || "(empty)" }),
      ])
    );

    // [Route]
    var hits = Array.isArray(detail.playbook_hits) ? detail.playbook_hits : [];
    var hitsText =
      hits.length > 0
        ? hits.map(BP.formatPlaybookHit).join(", ")
        : "(none)";

    bodyEl.appendChild(
      el("div", { className: "receipt-section" }, [
        el("h4", { text: "Route & Context" }),
        el("div", { className: "receipt-box route-grid" }, [
          el("div", { text: "fast_path: " + String(Boolean(detail.fast_path)) }),
          el("div", {
            text:
              "history: " +
              (detail.history_msg_count || 0) +
              " msgs (" +
              (detail.history_char_count || 0) +
              " chars)",
          }),
          el("div", { text: "playbook_hits: " + hitsText }),
        ]),
      ])
    );

    // [Timeline]
    var timelineSec = el("div", { className: "receipt-section" }, [
      el("h4", { text: "Harbor Receipt Timeline" }),
    ]);

    var timeline = Array.isArray(detail.timeline) ? detail.timeline : [];
    if (timeline.length === 0) {
      timelineSec.appendChild(
        el("div", { className: "receipt-box", text: "(no LLM or tool steps)" })
      );
    } else {
      timeline.forEach(function (group) {
        var iterBox = el("div", { className: "timeline-iter" }, [
          el("div", { className: "timeline-iter-title", text: "Iteration #" + group.iteration }),
        ]);

        var llmCalls = Array.isArray(group.llm_calls) ? group.llm_calls : [];
        if (llmCalls.length === 0) {
          iterBox.appendChild(
            el("div", { className: "timeline-llm", text: "(no LLM call in this iteration)" })
          );
        } else {
          llmCalls.forEach(function (u) {
            var isErr = u.action === "error" || Boolean(u.event);
            var started = u.started_at_taipei ? " @ " + u.started_at_taipei : "";
            var dur = u.duration_ms !== undefined ? u.duration_ms + "ms" : "?ms";
            var text;
            if (isErr) {
              var st = u.status_code !== null && u.status_code !== undefined ? " status=" + u.status_code : "";
              text =
                "LLM ERROR" +
                started +
                " (" +
                dur +
                " | " +
                (u.event || "error") +
                st +
                ") " +
                (u.error || "");
            } else {
              var act = u.action ? " | " + u.action : "";
              text =
                "LLM" +
                started +
                " (" +
                dur +
                " | " +
                (u.prompt || 0) +
                " -> " +
                (u.completion || 0) +
                " tok" +
                act +
                ")";
            }
            iterBox.appendChild(
              el("div", {
                className: "timeline-llm" + (isErr ? " is-error" : ""),
                text: text.trim(),
              })
            );
          });
        }

        var iterTools = Array.isArray(group.tools) ? group.tools : [];
        iterTools.forEach(function (tool) {
          var ok = Boolean(tool.ok);
          var toolBox = el("div", {
            className: "timeline-tool" + (ok ? "" : " tool-fail"),
          });

          var sizeStr =
            tool.result_size !== null && tool.result_size !== undefined
              ? ", size=" + tool.result_size
              : "";
          var durStr =
            tool.duration_ms !== null && tool.duration_ms !== undefined
              ? tool.duration_ms + "ms"
              : "?ms";

          var formattedArgs = BP.formatToolArgs(tool.args);
          toolBox.appendChild(
            el("div", { className: "tool-head" }, [
              el("span", {
                className: "tool-call-sig",
                text: (tool.name || "?") + "(" + formattedArgs + ")",
              }),
              el("span", {
                className: ok ? "tool-status-ok" : "tool-status-fail",
                text: (ok ? "OK" : "FAIL") + " (" + durStr + sizeStr + ")",
              }),
            ])
          );

          if (tool.date_range) {
            toolBox.appendChild(
              el("div", {
                className: "tool-detail-line",
                text: "date_range: " + tool.date_range,
              })
            );
          }

          if (Array.isArray(tool.evidence_preview) && tool.evidence_preview.length > 0) {
            var ul = el("ul", { className: "evidence-list" });
            tool.evidence_preview.forEach(function (ev) {
              var pub = ev.published_at || "?";
              var sym = ev.symbol ? " [" + ev.symbol + "]" : "";
              var src = ev.source ? ev.source + ": " : "";
              var hl = ev.headline || "";
              ul.appendChild(el("li", { text: "[" + pub + "]" + sym + " " + src + hl }));
            });
            toolBox.appendChild(ul);
          } else {
            if (Array.isArray(tool.published_dates) && tool.published_dates.length > 0) {
              toolBox.appendChild(
                el("div", {
                  className: "tool-detail-line",
                  text: "published_dates: " + tool.published_dates.join(", "),
                })
              );
            }
            if (tool.summary_preview) {
              toolBox.appendChild(
                el("div", {
                  className: "tool-detail-line",
                  text: "preview: " + tool.summary_preview,
                })
              );
            }
          }

          if (tool.error) {
            toolBox.appendChild(
              el("div", {
                className: "tool-detail-line is-error",
                text: "error: " + tool.error,
              })
            );
          }

          iterBox.appendChild(toolBox);
        });

        timelineSec.appendChild(iterBox);
      });
    }
    bodyEl.appendChild(timelineSec);

    // [Reply]
    var replyBox;
    if (detail.legacy_no_reply || detail.reply === null || detail.reply === undefined) {
      replyBox = el("div", {
        className: "receipt-box reply-box reply-legacy",
        text:
          "（舊版 trace 未記錄回覆全文，reply_char_count=" +
          (detail.reply_char_count || 0) +
          "）",
      });
    } else {
      replyBox = el("div", {
        className: "receipt-box reply-box",
        text: String(detail.reply),
      });
    }
    bodyEl.appendChild(
      el("div", { className: "receipt-section" }, [
        el("h4", { text: "Reply / Summary (" + (detail.reply_char_count || 0) + " chars)" }),
        replyBox,
      ])
    );
  }

  function syncSelectedTableRow() {
    var selectedId = state.selectedTraceDetail ? state.selectedTraceDetail.trace_id : null;
    var rows = byId("trace-tbody").querySelectorAll("tr[data-trace-id]");
    rows.forEach(function (r) {
      if (selectedId && r.dataset.traceId === selectedId) {
        r.classList.add("selected");
      } else {
        r.classList.remove("selected");
      }
    });
  }

  function clearSelectedTrace() {
    state.selectedTraceSummary = null;
    state.selectedTraceDetail = null;
    state.nodeStates = {};
    renderWorkflow();
    renderInspector();
    renderReceipt();
    syncSelectedTableRow();
  }

  function selectTrace(summary) {
    state.selectedTraceSummary = summary;
    state.loadingDetail = true;

    var params = new URLSearchParams();
    if (summary.chat_id) {
      params.set("chat_id", summary.chat_id);
    }
    var url =
      "/api/traces/" +
      encodeURIComponent(summary.trace_id) +
      (params.toString() ? "?" + params.toString() : "");

    fetch(url, { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("HTTP " + resp.status);
        }
        return resp.json();
      })
      .then(function (detail) {
        state.loadingDetail = false;
        state.selectedTraceDetail = detail;
        if (detail.task && BP.WORKFLOWS[detail.task]) {
          state.activeTask = detail.task;
          var ordered = getOrderedNodeIds(detail.task);
          if (!state.selectedNodeId || ordered.indexOf(state.selectedNodeId) === -1) {
            state.selectedNodeId = ordered[0] || null;
          }
        }
        recomputeNodeStates();
        renderTabs();
        renderWorkflow();
        renderInspector();
        renderReceipt();
        syncSelectedTableRow();
      })
      .catch(function (err) {
        state.loadingDetail = false;
        setOfflineMode(true, "無法載入 Trace 詳情（" + err.message + "），仍可檢視流程藍圖。");
      });
  }

  function fetchTraces() {
    state.loadingTraces = true;
    var tbody = byId("trace-tbody");
    clearChildren(tbody);
    tbody.appendChild(
      el("tr", {}, [
        el("td", { colspan: "8", className: "empty-cell", text: "載入 Trace 中..." }),
      ])
    );

    var params = new URLSearchParams();
    params.set("task", byId("filter-task").value || "all");
    var outcome = byId("filter-outcome").value;
    if (outcome) {
      params.set("outcome", outcome);
    }
    var chatId = byId("filter-chat-id").value.trim();
    if (chatId) {
      params.set("chat_id", chatId);
    }
    var since = byId("filter-since").value;
    if (since) {
      params.set("since", since);
    }
    params.set("limit", byId("filter-limit").value || "30");

    fetch("/api/traces?" + params.toString(), { headers: { Accept: "application/json" } })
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
        state.loadingTraces = false;
        setOfflineMode(false);
        renderTraceTable(payload);
      })
      .catch(function (err) {
        state.loadingTraces = false;
        setOfflineMode(
          true,
          "目前為離線純藍圖模式（API 錯誤：" + err.message + "），仍可檢視三大任務流程與節點說明。"
        );
        clearChildren(tbody);
        tbody.appendChild(
          el("tr", {}, [
            el("td", {
              colspan: "8",
              className: "empty-cell",
              text: "無法連線至 /api/traces，請確認 local_server 或後端連線後點擊「重新整理」。",
            }),
          ])
        );
      });
  }

  function bootstrapApi() {
    if (window.location.protocol === "file:") {
      setOfflineMode(
        true,
        "目前以本機檔案（file://）開啟，處於離線純藍圖模式；執行 make dashboard 可連線查詢 Trace。"
      );
      renderTraceTable({ traces: [], count: 0, limit: 30, fetched: 0, truncated: false, backend: "offline" });
      return;
    }

    fetch("/api/meta", { headers: { Accept: "application/json" } })
      .then(function (resp) {
        if (!resp.ok) {
          throw new Error("HTTP " + resp.status);
        }
        return resp.json();
      })
      .then(function (meta) {
        renderMeta(meta);
        fetchTraces();
      })
      .catch(function (err) {
        setOfflineMode(
          true,
          "目前為離線純藍圖模式（無法連線至 /api/meta：" + err.message + "），仍可自由檢視流程節點說明。"
        );
        clearChildren(byId("trace-tbody"));
        byId("trace-tbody").appendChild(
          el("tr", {}, [
            el("td", {
              colspan: "8",
              className: "empty-cell",
              text: "API 離線，無法載入 Trace 列表。",
            }),
          ])
        );
      });
  }

  function parseLocationHash() {
    var raw = (window.location.hash || "").replace(/^#/, "");
    if (raw === "tables") {
      return { view: "tables", tableName: null };
    }
    if (raw.indexOf("tables/") === 0) {
      var tbl = decodeURIComponent(raw.slice("tables/".length));
      return { view: "tables", tableName: tbl || null };
    }
    return { view: "workflows", tableName: null };
  }

  function updateHash(hashValue) {
    if (window.location.hash !== hashValue) {
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, "", hashValue);
      } else {
        window.location.hash = hashValue;
      }
    }
  }

  function switchView(view, tableName, updateUrl) {
    var normalized = view === "tables" ? "tables" : "workflows";
    state.activeView = normalized;

    var wfView = byId("workflows-view");
    var tblView = byId("tables-view");
    var taskTabs = byId("task-tabs");
    var wfTab = byId("view-tab-workflows");
    var tblTab = byId("view-tab-tables");

    if (normalized === "tables") {
      wfView.classList.add("hidden");
      taskTabs.classList.add("hidden");
      tblView.classList.remove("hidden");
      wfTab.classList.remove("active");
      wfTab.setAttribute("aria-selected", "false");
      tblTab.classList.add("active");
      tblTab.setAttribute("aria-selected", "true");
      if (updateUrl) {
        updateHash(tableName ? "#tables/" + encodeURIComponent(tableName) : "#tables");
      }
      if (window.DataTableExplorer) {
        window.DataTableExplorer.activate(tableName || null);
      }
    } else {
      tblView.classList.add("hidden");
      wfView.classList.remove("hidden");
      taskTabs.classList.remove("hidden");
      tblTab.classList.remove("active");
      tblTab.setAttribute("aria-selected", "false");
      wfTab.classList.add("active");
      wfTab.setAttribute("aria-selected", "true");
      if (updateUrl) {
        updateHash("#workflows");
      }
      window.requestAnimationFrame(drawEdges);
    }
  }

  function bindEvents() {
    byId("view-tab-workflows").addEventListener("click", function () {
      switchView("workflows", null, true);
    });
    byId("view-tab-tables").addEventListener("click", function () {
      switchView("tables", null, true);
    });

    window.addEventListener("hashchange", function () {
      var parsed = parseLocationHash();
      switchView(parsed.view, parsed.tableName, false);
    });

    if (window.DataTableExplorer && window.DataTableExplorer.configure) {
      window.DataTableExplorer.configure({
        onTableChange: function (tableName) {
          if (state.activeView === "tables") {
            updateHash("#tables/" + encodeURIComponent(tableName));
          }
        },
        onOpenTrace: function (traceId, chatId) {
          switchView("workflows", null, true);
          selectTrace({ trace_id: traceId, chat_id: chatId || "" });
        },
      });
    }

    byId("clear-trace-btn").addEventListener("click", clearSelectedTrace);
    byId("refresh-btn").addEventListener("click", function () {
      if (state.offline) {
        bootstrapApi();
      } else {
        fetchTraces();
      }
    });
    byId("retry-connect-btn").addEventListener("click", bootstrapApi);

    byId("filter-task").addEventListener("change", function () {
      populateOutcomeOptions();
      var chosen = byId("filter-task").value;
      if (chosen !== "all" && BP.WORKFLOWS[chosen]) {
        switchTask(chosen, false);
      }
    });

    byId("filter-form").addEventListener("submit", function (evt) {
      evt.preventDefault();
      fetchTraces();
    });

    byId("reset-filters-btn").addEventListener("click", function () {
      byId("filter-task").value = "all";
      populateOutcomeOptions();
      byId("filter-outcome").value = "";
      byId("filter-chat-id").value = "";
      byId("filter-since").value = "";
      byId("filter-limit").value = "30";
      if (!state.offline) {
        fetchTraces();
      }
    });

    // Keyboard shortcuts: Esc closes JSON drawer or clears trace selection; Left/Right cycles nodes
    document.addEventListener("keydown", function (evt) {
      var tag = evt.target && evt.target.tagName ? evt.target.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "select" || tag === "textarea") {
        return;
      }
      if (evt.key === "Escape") {
        if (state.activeView === "tables") {
          if (window.DataTableExplorer && window.DataTableExplorer.isDrawerOpen()) {
            window.DataTableExplorer.closeDrawer();
          }
          return;
        }
        if (state.selectedTraceDetail) {
          clearSelectedTrace();
        }
      } else if (state.activeView === "workflows" && (evt.key === "ArrowRight" || evt.key === "ArrowLeft")) {
        var ordered = getOrderedNodeIds(state.activeTask);
        if (ordered.length === 0) {
          return;
        }
        var idx = ordered.indexOf(state.selectedNodeId);
        var nextIdx =
          evt.key === "ArrowRight"
            ? (idx + 1) % ordered.length
            : (idx - 1 + ordered.length) % ordered.length;
        state.selectedNodeId = ordered[nextIdx];
        renderWorkflow();
        renderInspector();
      }
    });

    window.addEventListener("resize", function () {
      if (state.activeView === "workflows") {
        window.requestAnimationFrame(drawEdges);
      }
    });
  }

  function init() {
    var ordered = getOrderedNodeIds(state.activeTask);
    state.selectedNodeId = ordered[0] || null;
    renderTabs();
    renderWorkflow();
    renderInspector();
    renderReceipt();
    bindEvents();
    var initial = parseLocationHash();
    if (initial.view === "tables") {
      switchView("tables", initial.tableName, false);
    }
    bootstrapApi();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
