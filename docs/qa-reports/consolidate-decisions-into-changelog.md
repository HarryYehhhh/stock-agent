# QA Report — `consolidate-decisions-into-changelog`

- **日期**：2026-12-28
- **Evaluator**：獨立驗收工程師
- **工作區**：`/Users/yehhungwei/stock-agent`
- **Branch**：`main`（Base SHA: `2f0b2d3`，未執行 commit/push）
- **驗證循環**：Round 2（Round 1 驗收 15 份 ADR 整合與斷鏈清理；Round 2 追加驗收全面移除 CHANGELOG `- 驗證：` 欄位與規範對齊）
- **Verdict**：**✅ Pass**

---

## 1. 需求 Checklist

| # | 驗收項目 | Status | Note |
|---|---|---|---|
| 1 | 原 `docs/decisions/0001`～`0015` 全部 15 份 ADR 皆已整合至 `docs/CHANGELOG.md` 對應條目，無遺漏、無重複錯置 | ✅ Pass | 透過 `git show HEAD:docs/decisions/<file>` 逐份比對，15 份 ADR 完整對應至 14 個 `- 決策：` 區塊（0013 與 0014 同屬 `2026-07-29 — request-trace-and-corrections` 拆為兩條子項目） |
| 2 | 每條 `- 決策：` 簡潔明瞭（選了什麼、不選什麼、原因與代價/取捨），無過度堆砌程式碼或底層實作細節 | ✅ Pass | 全部 15 份決策皆為 2～3 句精煉摘要，含 ADR-0006 後續於 2026-07-26 修訂之快取演進，無程式碼或 schema 細節堆砌 |
| 3 | `docs/decisions/` 目錄已完全移除 | ✅ Pass | `test ! -d docs/decisions` 通過，原 15 份 ADR 與 `README.md` 共 16 檔皆已刪除 |
| 4 | 目標檔案與程式碼／測試中無殘留指向 `docs/decisions/` 的斷鏈（歷史 `docs/specs/`、`docs/contracts/`、`docs/qa-reports/` 依 Non-goal 保留不動） | ✅ Pass | 對 `docs/CHANGELOG.md`、`docs/changelog.d/`、`.agents/skills/sprint/SKILL.md`、`AGENTS.md`、`CLAUDE.md`、`docs/TASKS.md`、`docs/local-daily-schedule.md`、`src/`、`tests/` 及全主工作區掃描，結果皆為 `NO MATCHES` |
| 5 | 未誤動 `scripts/merge_changelog_fragments.py` 或任何業務邏輯 | ✅ Pass | `git diff scripts/merge_changelog_fragments.py` 為 0 行；`src/`（2 檔）與 `tests/`（1 檔）僅更新 docstring 註解，無任何業務邏輯異動 |
| 6 | 工作流規範同步更新（`docs/CHANGELOG.md`、`docs/changelog.d/README.md`、`.agents/skills/sprint/SKILL.md`、`AGENTS.md`、`CLAUDE.md`） | ✅ Pass | 皆已將 `- 決策：` 納入格式範本與 Sprint Planner 指引，不再要求建立獨立 ADR 檔案 |
| 7 | `scripts/merge_changelog_fragments.py` 與目前 `docs/CHANGELOG.md` 完全相容 | ✅ Pass | `tests/test_merge_changelog_fragments.py` 16/16 passed；複本獨立實測可正常插入含 `- 決策：` 之碎片檔並清除碎片 |
| 8 | （Round 2 追加）`docs/CHANGELOG.md` 全檔移除 `- 驗證：` 行，且頂部格式說明、獨立 marker 行及所有歷史條目完整無損 | ✅ Pass | `HEAD` 原 34 條 `- 驗證：` 行已全數移除（現行 0 條）；95 個歷史標題、95 條歷史 `- 備註：`、96 條 `- 連結：`、15 處 `- 決策：` 及第 19 行獨立 marker 皆逐項核對完整無損 |
| 9 | （Round 2 追加）`docs/changelog.d/README.md`、`.agents/skills/{feature,sprint}/SKILL.md` 及本次碎片檔同步移除 `- 驗證：` 並規範一致 | ✅ Pass | 皆已改為聚焦「改動原因、變更摘要與方案取捨」，明確指引詳細測試留於 `docs/qa-reports/`；全規範目錄 grep `- 驗證：` 僅剩本次碎片檔敘述文字內說明變更本身 |
| 10 | （Round 2 追加）實測 `scripts/merge_changelog_fragments.py` 合併本次更新後碎片檔至 `docs/CHANGELOG.md` 複本 | ✅ Pass | 系統 `python3` 複本實測精準插入獨立 marker 正下方、刪除原碎片檔、保留 `README.md` 且合併結果 0 條 `- 驗證：` 行 |

---

## 2. 15 份 ADR 完整性對照表

| 原 ADR 檔案（`HEAD`） | `docs/CHANGELOG.md` 對應條目（行號） | 核對結果 |
|---|---|---|
| `0001-local-first-storage-backend.md` | `2026-07-20 15:18 — local-first-storage-sprint`（L444） | ✅ 涵蓋選 SQLite、不選真雲端/模擬器/JSON、原因與手動同步代價 |
| `0002-per-subscriber-watchlist-migration.md` | `2026-07-22 — per-subscriber-watchlist-sprint`（L428） | ✅ 涵蓋就地遷移、不清空/不疊覆寫層、統一命名與建表順序／雲地分岔代價 |
| `0003-storage-backend-strategy.md` | `2026-07-22 — storage-backend-strategy-sprint`（L412） | ✅ 涵蓋結構型別介面、不強制繼承/不補空殼、僅本地方法不在共用介面之代價 |
| `0004-dynamodb-production-tables.md` | `2026-07-24 — dynamodb-backend-pr1`（L367） | ✅ 涵蓋 4 獨立表＋應用端 join＋條件寫入、不採單表/反向索引、線性查詢與切換日重推代價 |
| `0005-dynamodb-source-of-truth-downsync.md` | `2026-07-24 — dynamodb-downsync`（L338） | ✅ 涵蓋雲端權威＋午夜全量單交易鏡射、不做雙向合併/空表保護、每日粒度與誤刪鏡射代價 |
| `0006-daily-pipeline-to-cloud.md` | `2026-07-24 — cloud-daily-pipeline`（L329） | ✅ 涵蓋全面上雲、新聞落庫、大盤摘要演進（含 2026-07-26 借新聞表快取修訂）、告警綁定與切換停本地排程代價 |
| `0007-schedule-split-observability-golive.md` | `2026-07-24 — observability-golive`（L320） | ✅ 涵蓋 08:00/10:00 雙排程、缺 mode fail-fast、複用通知去重表與寄信告警、語意重載與手動分兩次觸發代價 |
| `0008-knowledge-base-retrieval-strategy.md` | `2026-07-25 — knowledge-base`（L291） | ✅ 涵蓋純 stdlib BM25＋英文詞/中文 bigram＋標題加權、不引入向量/分詞/第三方、缺跨詞泛化代價 |
| `0009-playbook-grounding-pre-injection.md` | `2026-07-27 — playbook-grounding`（L225） | ✅ 涵蓋拆出手冊＋前置檢索注入（與 KB 分索引）、不堆疊系統提示詞/不做成工具、門檻校準與字面未命中退回代價 |
| `0010-snapshot-audit-offline-llm-judge.md` | `2026-07-27 — snapshot-audit`（L200） | ✅ 涵蓋本機離線批次匯出＋BM25＋LLM 裁判、不線上即時驗證/不進版控、時間錯位與字面/模型誤差代價 |
| `0011-news-haystack.md` | `2026-07-27 — news-haystack`（L190） | ✅ 涵蓋併入同一快照混合索引＋帶類型詞標題、不另建樹/不動裁判核心、大規模稀釋與快取短 TTL 代價 |
| `0012-news-section-date-granularity.md` | `2026-07-27 — news-section-granularity`（L180） | ✅ 涵蓋標的或類別×日期切細＋縮摘要＋拉高取證上限、不單拉上限/不重寫二段檢索、極端爆量截斷與精簡摘要代價 |
| `0013-request-trace-persistence.md` | `2026-07-29 — request-trace-and-corrections`（L140 子項 1） | ✅ 涵蓋統一儲存層獨立落地、不靠純雲端日誌/不併對話表、額外資料表與離線聚合代價 |
| `0014-corrections-controlled-feedback-loop.md` | `2026-07-29 — request-trace-and-corrections`（L140 子項 2） | ✅ 涵蓋明確指令＋待審隔離＋人工核准匯出經 PR 生效、不自動偵測/不執行期直注、無法即時生效與僅捕主動標記代價 |
| `0015-local-readonly-workflow-trace-dashboard.md` | `2026-12-25 — workflow-trace-dashboard`（L46） | ✅ 涵蓋整合本機伺服器＋零建置靜態前端＋唯讀護欄與有界查詢、不上雲/無框架/無新索引、僅本機檢視與藍圖同步維護代價 |

---

## 3. Test Results

| 測試項目 | 指令 | 結果 |
|---|---|---|
| Changelog 碎片彙整單元測試 | `PYTHONPATH=src uv run pytest tests/test_merge_changelog_fragments.py -v` | **16 passed** in 0.07s |
| 全套件單元測試（排除本地 socket integration） | `PYTHONPATH=src uv run pytest tests/ --ignore=tests/test_local_integration.py -v` | **695 passed, 1 failed** in 14.15s（該 1 筆失敗為既有測試硬編碼日期撞期，詳見 §4 與 §5） |
| 複本 Smoke Test（`scripts/merge_changelog_fragments.py`） | 系統 `python3` 對 `docs/CHANGELOG.md` 臨時複本執行插入含 `- 決策：` 之測試碎片（Round 1）與實際碎片檔 `2026-12-28-consolidate-decisions-into-changelog.md`（Round 2） | **PASS**（皆精準插入獨立 marker 正下方、刪除碎片檔、保留 `README.md`、合併後 0 條 `- 驗證：` 行） |
| Round 2 碎片彙整單元測試重跑 | `PYTHONPATH=src uv run pytest tests/test_merge_changelog_fragments.py -v` | **16 passed** in 0.07s |

---

## 4. 獨立重測輸出

### 4.1 斷鏈與目錄移除驗證
```bash
test ! -d docs/decisions && echo "docs/decisions REMOVED"
# -> docs/decisions REMOVED

grep -rn "docs/decisions" docs/CHANGELOG.md docs/changelog.d/ \
  .agents/skills/sprint/SKILL.md AGENTS.md CLAUDE.md \
  docs/TASKS.md docs/local-daily-schedule.md src/ tests/
# -> NO MATCHES

grep -rn "docs/decisions" . --exclude-dir=.git --exclude-dir=.venv \
  --exclude-dir=.pytest_cache --exclude-dir=.worktrees \
  | grep -v "^./docs/specs/" | grep -v "^./docs/contracts/" | grep -v "^./docs/qa-reports/"
# -> NO OTHER MATCHES

git diff scripts/merge_changelog_fragments.py | wc -l
# -> 0
```

### 4.2 `scripts/merge_changelog_fragments.py` 複本獨立實測
使用臨時目錄複製目前 `docs/CHANGELOG.md` 並建立含 `- 決策：` 欄位之測試碎片檔 `2026-12-28-smoke-test.md`：
- 輸出：`Assembled 1 changelog fragment(s) into .../CHANGELOG.md.`
- 驗證：`index(marker) < index(new entry) < index(2026-12-27 entry)`、`- 決策：` 完整保留、原碎片檔已刪除、`README.md` 完整保留。

### 4.3 `tests/test_market_summary.py` 失敗根因獨立查證
失敗案例：`tests/test_market_summary.py::test_get_market_summary_tool_unaffected_by_pushed_state_and_cache_isolated_from_news_only`（L1626–L1658）。
- 檢查原始碼 L1655：`monkeypatch.setattr(ms, "taipei_today", lambda: date(2026, 12, 28))`（原意模擬「隔天」查詢）。
- 因今日系統日期正好為 `2026-12-28`（Asia/Taipei），步驟 2 已寫入 `date=2026-12-28` 快取，步驟 3 硬編碼同日導致命中步驟 2 快取（log 顯示 `market summary cache hit (date=2026-12-28 days_back=1 hash=1b929afc6e061032), skipping Groq call`）。
- 結論：100% 為既有測試硬編碼日期之既有問題，與本次純文件／docstring 變更完全無關。

### 4.4 Round 2 結構完整性與實際碎片檔合併重測
比對 `HEAD:docs/CHANGELOG.md` 與目前 `docs/CHANGELOG.md`：
- `- 驗證：` 行數：`34` → `0`。
- `## ` 歷史條目標題：`95 == 95`（逐行相等）。
- 歷史 `- 備註：` 行數：`95 == 95`（逐行相等）。
- `- 連結：` 行數：`96 == 96`。
- `- 決策：` 區塊數：`15`（含格式範例 1 處 + 14 處歷史條目涵蓋 15 份 ADR）。
- 獨立 marker 行 `<!-- 新條目從這裡開始 -->` 位於第 19 行，完好無損。

以臨時目錄複製 `docs/CHANGELOG.md`、`docs/changelog.d/README.md` 與實際碎片檔 `docs/changelog.d/2026-12-28-consolidate-decisions-into-changelog.md`，執行 `python3 scripts/merge_changelog_fragments.py`：
- 輸出：`Assembled 1 changelog fragment(s) into .../CHANGELOG.md.`
- 驗證：`index(marker) < index(2026-12-28 entry) < index(2026-12-27 entry)`、原碎片檔已刪除、`README.md` 保留、合併後全檔 `0` 條以 `- 驗證：` 開頭之行。

---

## 5. Findings

### 🔴 Critical
無（0 件）。

### 🟡 Warning
無（0 件）。

### 🟢 Info / 範圍外觀察
1. **既有測試硬編碼日期撞期（範圍外）**：`tests/test_market_summary.py:1655` 將「隔天」硬編碼為 `date(2026, 12, 28)`，導致在 `2026-12-28` 當天執行時與步驟 2 的真實日期撞期而誤中快取失敗。建議後續另開小修正改為相對日期（如 `taipei_today() + timedelta(days=1)`）。

### ✅ 亮點
- 15 份歷史 ADR 精準收斂為 14 個 `- 決策：` 區塊，行文統一且簡潔（每份皆涵蓋「選了什麼／不選什麼／原因／代價」），大幅降低未來查閱決策脈絡的跳轉成本。
- 全主工作區無斷鏈殘留，歷史 `docs/specs/`、`docs/contracts/`、`docs/qa-reports/` 嚴格遵守 Non-goal 未被誤改，`scripts/merge_changelog_fragments.py` 與業務邏輯零變動。

---

## 6. 結論

**✅ Pass（Round 2 複驗通過）** — Round 1 與 Round 2 追加需求所有驗收項目皆獨立驗證通過（🔴 0、🟡 0、🟢 1 範圍外觀察），可進入收尾與合併流程。
