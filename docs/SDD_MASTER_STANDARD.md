# Plan/SDD Master Standard v1.0

> 制度化文件：將回測研究的嚴謹性從「知道要檢查」提升到「強制執行、強制輸出、強制判決」。
> 所有 `docs/plans/` 中的新 SDD 必須遵循本標準。
> 更新時間: 2026-03-12

---

## ▍核心原則

**問題通常不是「沒想到」，而是沒有把風險制度化到 spec → code → output → verdict 的整條鏈上。**

每一條 SDD 規格都必須形成完整的四環鏈：

```
§ spec rule  →  code implementation  →  report output field  →  verdict rule + fail condition
```

若任何一環缺失，該規格等於不存在。

---

## ▍10 條永久規則（Permanent Rules）

所有 SDD 必須遵守。違反任何一條等同 SDD incomplete。

### PR-1. Spec 必須有 Code→Output→Verdict 鏈

每一項 spec 條目都必須映射到：
- **Code**: 哪個函數/邏輯實作它
- **Output**: report 中的哪個欄位呈現它
- **Verdict**: 什麼數值判定 PASS/FAIL/INCONCLUSIVE

**反例**：「需檢查 coverage」但 report 中無 coverage 表，verdict 中無 coverage 門檻 → 無效。

### PR-2. 三態判決（Three-State Verdicts）

所有判決只能是 `PASS / FAIL / INCONCLUSIVE`。
- 不允許二態（PASS/FAIL）
- 不允許 soft pass、conditional pass、marginal pass
- PASS_CANDIDATE 可作為最終 verdict 的特殊上限（post-hoc hypothesis 場景）

### PR-3. 小樣本只能 INCONCLUSIVE

N 不足的分段不得 PASS 或 FAIL。
- 必須預先定義所有 MIN_N 門檻（per-year, per-half, per-fold, per-OOS）
- 小於門檻 → 強制 INCONCLUSIVE
- 不得用 `if N < threshold: auto_pass` 的寫法

### PR-4. 聚合不足以判決（Aggregate Alone Is Insufficient）

aggregate improvement 不可單獨作為 production verdict。必須同時有：
- per-year decomposition
- H1/H2 分段
- per-TF（若跨 TF）
- per-fold OOS

任何 aggregate-only 結論必須標記為 preliminary。

### PR-5. 條件式元件需 Trade-Level 歸因

conditional component（regime overlay, breadth filter, gate）不得僅憑 episode-level 驗證。
- 必須有 trade-level matched comparison
- triggered vs non-triggered 必須分開計算
- 必須回答「在 gate 真正啟動的那些 trades 中，效果如何？」
- 參見 `conditional-component-validation` skill

### PR-6. Cross-TF 必須 Closed-Bar 紀律

任何 cross-TF signal alignment：
- 必須使用 `np.searchsorted(ts, entry_ts, side="right") - 1`
- 只允許使用最近已完成的 bar
- 不得 forward-fill current bar
- SDD 必須在 §Implementation 中明文記錄 T-1 規則
- Code 必須有 spot-check assertion

### PR-7. Baseline 契約必須鎖定

每個 scenario 必須有自己的 **matched baseline**：
- matched = 在該 scenario 所需 enrichment 欄位皆有效的 trades
- 不同 scenario 的 baseline 不可混用
- 不可用跨 scenario PF 高低作為結論依據
- SDD 必須在 §Scenario Matrix 中列出每個 baseline 的精確定義

### PR-8. Canonical Metric 函數為必要

所有 metric 計算必須來自 canonical source：
- PF: `compute_pf`
- MaxDD: `compute_max_dd`
- MACD: `compute_macd`
- ADX: `compute_adx`
- 不得在 research script 中自行重寫
- SDD §Implementation 必須列出所有 canonical imports

### PR-9. Report 必須輸出 Coverage/NaN/排除/群體差異

report 中不可只有 summary metrics。必須包含：
- coverage 統計（valid N / total N / %）
- NaN 分佈（per-year, per-symbol if material）
- exclusion 清單（哪些 trades 被排除、為什麼）
- population difference（baseline vs gated 的 universe 差異）

### PR-10. FAIL 必須有失敗分解

FAIL verdict 不可只寫「FAIL」。必須包含：
- 主要失敗原因（哪個 module、什麼數字）
- 失敗模式分類（temporal artifact? single-year dominance? subgroup overfit?）
- 推薦的後續動作（close direction? retry with modification? collect more data?）

---

## ▍14 段 SDD 模板結構

每份新 SDD 必須包含以下章節。可根據實驗類型省略標記 N/A 的章節，但不得無聲跳過。

### §1. Objective — 目標聲明

- 本研究的唯一主問題（一句話）
- 本研究 **不是** 要驗證什麼（Non-objectives）
- 為什麼這個問題值得測試

### §2. Contamination Risk Catalog — 污染風險目錄 ⭐ HIGH PRIORITY

**所有已知偏差風險的正式清單**，不是備註。按 5 大類逐一列出：

| 類別 | 典型風險 |
|------|---------|
| **Temporal** | 時間主導（單年佔比過大）、H1/H2 不對稱、regime 週期效應 |
| **Sample** | 小樣本 auto-pass、coverage 缺口、survivorship |
| **Structural** | lookahead（cross-TF 未 close bar）、pipeline drift、warmup 不足 |
| **Aggregation** | aggregate 掩蓋 subgroup、ecological fallacy、universe mismatch |
| **Metric** | denominator-zero、NaN leak、PF 對小 N 不穩定 |

每項風險必須有：
1. 風險描述（2-3 句）
2. 正式處理方式（code 層面如何防守）
3. 對應的 output field（report 如何驗證已防守）

### §3. Scope and Non-Scope

- In scope: 精確列出要測什麼
- Out of scope: 精確列出不測什麼（防止 scope creep 和 post-hoc 追加）

### §4. Matched Baseline Contract — 匹配基準契約 ⭐ HIGH PRIORITY

- 每個 scenario 的 baseline universe 定義（Python filter expression）
- 明文禁止跨 scenario 比較 PF 高低
- 列出哪些 enrichment 欄位決定每個 baseline 的 valid universe

```
Scenario X:
  baseline_filter = df[cond_a & cond_b]   # exact code
  gated_filter = baseline[gate_cond]       # subset of baseline
  comparison: gated vs baseline (same universe)
```

### §5. Gate / Signal Definitions

- 精確的 gate 條件（布林表達式）
- NaN policy（fail-open vs fail-closed vs exclude）
- 適用範圍（哪些 TF、哪些 pattern）

### §6. Dataset and Pipeline Contract

- 資料流圖（哪些 phase、什麼順序）
- 不可變部分清單（不得在本研究中修改的邏輯）
- Canonical import 清單

### §7. Scenario Matrix

| Scenario | Baseline | Gate | Purpose | 可影響主判決？ |
|----------|----------|------|---------|--------------|
| ... | ... | ... | ... | Yes/No |

**規則**：只有標記 "Yes" 的 scenario 可進入最終 verdict 計算。Reference scenario 不得 rescue primary verdict。

### §8. Validation Modules

每個 module 必須有：
- Purpose（一句話）
- Method（計算方式）
- Required output fields（report 中的表格欄位）
- PASS rule（什麼數字判 PASS）
- FAIL rule（什麼數字判 FAIL）
- INCONCLUSIVE rule（什麼情況標記不確定）
- Anti-contamination rule（該 module 特有的防偏差規則）

**建議 module 清單**（可依實驗調整）：

| Module | Name | Purpose |
|--------|------|---------|
| 0 | Universe Integrity | Coverage/NaN/baseline floor verification |
| 1 | Per-Year Consistency | 年度穩定性（防止 temporal dominance） |
| 2 | H1/H2 Asymmetry | 前後半段是否一致（含 ratio 門檻） |
| 3 | K-Fold OOS | 多段 out-of-sample 穩定性 |
| 4 | Temporal Slope | 效益是否隨時間衰退 |
| 5 | Recent OOS | 最新資料是否仍支持 |
| 6 | C-1 Subgroup Risk | 選定 subgroup 的合理性驗證 |
| 7 | System-Level Impact | 實際部署對整體系統的影響 |

### §9. Verdict Engine

- Final verdict 允許值及其定義
- 哪些 module 必須 PASS、哪些可 INCONCLUSIVE
- PASS_CANDIDATE vs PASS 的區分條件
- **禁止 rescue 規則**：明文列出哪些 scenario 不可 rescue primary verdict

### §10. Minimum Sample Thresholds

```python
MIN_N_YEAR = ...
MIN_N_HALF = ...
MIN_N_FOLD = ...
MIN_N_OOS = ...
MIN_GATED_YEAR = ...
MIN_GATED_HALF = ...
MIN_GATED_FOLD = ...
MIN_GATED_OOS = ...
```

### §11. Required Output Tables

列出每張表的精確欄位。這是 report template 的 schema。

### §12. Mandatory Narrative Questions

列出 report 必須回答的問題清單（每題必須用文字回答，不可只貼表）。

### §13. Implementation Design

- Script path
- CLI contract (arguments, defaults, expected output)
- Canonical imports
- Key helper functions

### §14. Execution / Code / Report Checklists

見下方 6-Phase 架構。

---

## ▍6 階段 Checklist 架構

每份 SDD 的 checklist 必須按以下 6 階段組織。**Checklist 必須是可機器執行的**（每項可驗證 True/False），不可是模糊的敘述性建議。

### Phase 1 — Design（設計階段）

在寫任何 code 之前確認：

- [ ] 主研究問題已用一句話表述
- [ ] Non-objectives 已明確列出
- [ ] 所有已知 contamination risks 已逐一列出並有正式處理
- [ ] Matched baseline 已為每個 scenario 精確定義
- [ ] Gate 條件已用布林表達式寫出
- [ ] NaN policy 已決定（fail-open/fail-closed/exclude）
- [ ] 所有 validation modules 已有 PASS/FAIL/INCONCLUSIVE 門檻
- [ ] MIN_N 門檻已全部預先鎖定
- [ ] Verdict engine 已明文：哪些可 rescue、哪些不可
- [ ] 若為 post-hoc hypothesis，已標記為 PASS_CANDIDATE 上限

### Phase 2 — Execution（執行階段）

Run 過程中確認：

- [ ] raw trades N 已印出
- [ ] pipeline 每階段完成訊息已印出
- [ ] coverage 統計已計算並印出
- [ ] 每個 module 開始/完成訊息已印出
- [ ] 小樣本段落已標記 INCONCLUSIVE（不是 auto-PASS）
- [ ] coverage 異常已印出 warning

### Phase 3 — Code（程式碼正確性）

- [ ] 不重寫 canonical metric 函數
- [ ] T-1 alignment 使用 searchsorted(side="right") - 1
- [ ] 所有 matched baseline split 獨立實作
- [ ] 所有 ratio 計算有 denominator guard
- [ ] 所有空 DataFrame 有 empty-safe handling
- [ ] NaN/inf 進入報表前已標準化
- [ ] Gated subset 必為 baseline subset 的子集（有 assertion）
- [ ] Pipeline 不可變部分未被修改

### Phase 4 — Rigor（方法論嚴謹性）

- [ ] H1/H2 PASS 需同號 **且** ratio < 3.0x（dH2/dH1 asymmetry trap）
- [ ] K-fold 檢查 collapse（不只算正向 fold 數）
- [ ] Recent OOS N 不足 → INCONCLUSIVE（不是 auto-PASS）
- [ ] Aggregate 只作摘要，不可單獨 production verdict
- [ ] Conditional component 有 trade-level matched comparison
- [ ] Reference scenario 不可 rescue primary verdict
- [ ] System-level 不可 rescue primary verdict

### Phase 5 — Report（報告完整性）

- [ ] Header 有 script path, git hash, timestamp, input/output path
- [ ] Coverage section 有 MACD/SMA/intersection coverage
- [ ] Per-year table 列出所有年份（含小樣本標記）
- [ ] H1/H2 table 有 ratio 和 verdict
- [ ] Fold table 有 collapse 標記
- [ ] Recent OOS 有 verdict
- [ ] Narrative questions 每題有文字回答
- [ ] 最終結論有 PASS/FAIL/INCONCLUSIVE + 原因
- [ ] Post-hoc hypothesis 風險揭露存在（若適用）

### Phase 6 — Audit（事後審計）

Run 完成後確認：

- [ ] Main verdict、module verdicts、summary verdict 三者一致
- [ ] Reference scenario 沒有污染主結論
- [ ] System-level 沒有被誤當主結論
- [ ] HANDOFF / ACTIVE_THREADS / DEAD_ENDS 更新符合最終 verdict
- [ ] 若 FAIL：失敗原因、失敗模式、後續動作皆已記錄
- [ ] 若 PASS_CANDIDATE：guardrails 已列出

---

## ▍4 個思維習慣修正（Thinking Habits）

### TH-1. 先鎖 Success Criteria 再跑

在任何 code 執行前，PASS/FAIL/INCONCLUSIVE 門檻必須已經寫死在 SDD 中。不可先看結果再定門檻。

### TH-2. 不要信任 Aggregate

Aggregate 是起點，不是終點。好的 aggregate 可能由單一年份主導。壞的 aggregate 可能掩蓋穩定的 subgroup 效益。必須 decompose。

### TH-3. Checklist 必須可機器執行

「確認結果合理」不是 checklist item。「dPF > 0 AND N > MIN_N_YEAR」才是。每一項都必須能判 True/False。

### TH-4. 問「為什麼」而不只是「有沒有效」

FAIL 不是結束，是開始。FAIL 時必須回答：
- 主要失敗模式是什麼？（temporal artifact? regime-specific? structural contradiction?）
- 失敗是否 informative？（能否排除某類假說？）
- 是否暗示不同的測試方向？

---

## ▍品質分級（SDD Quality Tiers）

用於 code review 和 self-assessment：

| Tier | 標準 | 範例 |
|------|------|------|
| **S** | 14 段齊全 + 10 rules 全滿足 + contamination catalog + matched baseline + 6-phase checklist | G2 30m-Only SDD v2 |
| **A** | 結構完整但缺 1-2 段（如 §2 contamination catalog 不夠細） | V3 Block Bootstrap CI |
| **B** | 有 modules 和 verdict，但 baseline 未 lock 或 small-sample 未 guard | Early ADX WF plan |
| **C** | 基本 plan 格式，缺 verdict engine、缺 matched baseline、缺 contamination risk | Regime Distillation |
| **D** | 純任務清單，無 hypothesis、無 verdict、無 methodology | Agent team designs |

**新 SDD 至少應達到 A tier。S tier 為理想。C 或以下不可作為正式 research SDD。**

---

## ▍SDD Skeleton（快速起步模板）

```markdown
# [Feature/Experiment Name] — SDD v1

> Status: Draft / Review / Approved
> Primary artifact: `scripts/research/xxx.py`
> Output artifact: `backtest_results/xxx.md`

## 1. Objective
[一句話主問題]
本研究不是要驗證：[Non-objectives]

## 2. Contamination Risk Catalog
### R1. [Risk name]
風險：[description]
正式處理：[code-level defense]
對應 output：[report field]

### R2. ...

## 3. Scope and Non-Scope
### In scope
### Out of scope

## 4. Matched Baseline Contract
| Scenario | Baseline filter | Gated filter | Can affect verdict? |
...

## 5. Gate / Signal Definitions
[布林表達式 + NaN policy]

## 6. Dataset and Pipeline Contract
[資料流圖 + 不可變部分 + canonical imports]

## 7. Scenario Matrix
[table]

## 8. Validation Modules
### Module 0 — Universe Integrity
Purpose / Method / PASS / FAIL / INCONCLUSIVE / Anti-contamination

### Module 1 — Per-Year Consistency
...

## 9. Verdict Engine
[final verdict rules + rescue 禁止規則]

## 10. Minimum Sample Thresholds
[constants]

## 11. Required Output Tables
[per-table schema]

## 12. Mandatory Narrative Questions
[numbered list]

## 13. Implementation Design
[script path, CLI, imports]

## 14. Checklists
### 14.1 Design checklist
### 14.2 Execution checklist
### 14.3 Code checklist
### 14.4 Rigor checklist
### 14.5 Report checklist
### 14.6 Audit checklist
```

---

## ▍特徵化研究必備面板（Characterization Study Mandatory Panels）

> 源自 Fan Breakout Fat-Tail Characterization Study (2026-03-12) methodology review。
> 適用於所有 AUC-based ranking / feature characterization 研究。

### CP-1. Mandatory Effective-Feature-Space Disclosure

每份 characterization report 必須包含：

| 項目 | 說明 |
|------|------|
| total designed features | 設計階段預計使用的 feature 數量 |
| features present | dataset 中存在的 feature 數量 |
| features with non-zero variance | 有效變異的 feature 數量 |
| features excluded as placeholders / constants | 被排除的常數/placeholder feature 清單 |

**反例**：Coverage = 100% + Flag = OK 但實際值全零 → 不可視為「已測試」。

### CP-2. Mandatory Estimator Sanity Panel

每份使用 AUC-based ranking 的研究必須包含：

| 檢驗項目 | 期望結果 | FAIL 條件 |
|----------|----------|----------|
| Shuffled-feature AUC | ≈ 0.5 ± 3 SE | 偏差 > 5 SE |
| Inverted-label sanity check | AUC ≈ (1 - original AUC) | 不一致 |
| Constant-feature sanity check | AUC = 0.5000 exactly | ≠ 0.5 |
| Tie-heavy-feature check | 記錄 tie 比例 | tie > 50% 且無特殊處理 |
| Same-sample guarantee | ranking 和 control 使用相同樣本 | 樣本不匹配 |

若 shuffled AUC 偏差 > 5 SE → **所有 AUC-based 結論降級為 PROVISIONAL**，直到 estimator 修復。

### CP-3. Mandatory Pseudo-Replication Panel

每份 characterization / ranking 研究必須顯式報告：

| 項目 | 說明 |
|------|------|
| raw N | 原始交易筆數 |
| episode-dedup N | 同 TF episode dedup 後筆數 |
| cross-TF dedup N | 跨 TF dedup 後筆數 |
| symbol concentration (HHI) | 單一 symbol 主導度 |
| regime concentration | regime 分佈集中度（若 regime labels 有效） |

**不可僅以 HHI 排除偽重複**。HHI 衡量 symbol 集中度，不衡量 episode-level 或 cross-TF 偽重複。

### CP-4. Mandatory Claim-Boundary Section

每份研究 report 必須在結論前區分：

| 結論層級 | 定義 | 可用於 |
|----------|------|--------|
| **DESCRIPTIVE** | 從數據中觀察到的模式 | 假說生成 |
| **HYPOTHESIS_GENERATING** | 有理論機制支持的模式 | 設計驗證實驗 |
| **WALK_FORWARD_VALIDATED** | 通過 WF OOS 驗證 | Pilot 部署 |
| **PRODUCTION_SAFE** | 通過 WF + robustness + system-level | 正式部署 |

**規則**：任何結論不可跳級。DESCRIPTIVE 結論不可直接出現在 action item 中（除非標記為 DESCRIPTIVE_ONLY）。

---

## ▍Rollout Plan Design Patterns（RP-1 ~ RP-10）

> 源自 P0-fix Eligibility-First + Polars Cutover Substrate-First 兩份 plan 的設計原則。
> 適用於所有 production implementation plans、migration plans、infrastructure swap plans。
> 核心理念：把「隱含假設」變成明確契約，讓實作者不需要自己腦補驗證標準或 rollout 邊界。

### RP-1. Eligibility Before Ranking（選擇語義）

當需要從多個候選中選最佳者時，必須先套用低成本的 eligibility predicates，再 rank。
永遠不要 `max(all)` 再 filter — 必須 `max(eligible)`。
根本問題是 **max-before-filter**，不是單一 filter 的排序問題。

**適用場景**：pattern match selection、trade simulation entry、signal routing。

### RP-2. Staged Risk Surfaces（風險面分離）

當一個變更涉及「新增 API」和「改變既有契約」時，必須拆為兩個 commit：
- **Phase A**: 新增 API，不改變既有行為（所有 raw 呼叫方不受影響）
- **Phase B**: 在 callsite audit 確認完成後，才翻轉契約

永遠不要在同一個 commit 中同時「新增抽象」和「改變 default」。

### RP-3. Dependency-Ordered Rollout（依賴順序部署）

當多個 component 共用一個 substrate（如 I/O layer 被 compute layers 依賴），必須先驗證並翻轉 substrate。
下游 component 繼承 substrate 狀態，避免在每個 phase 重複驗證共用層。

**範例**: Polars I/O → VolDom → Breadth（因為 VolDom/Breadth 的 Polars path 已經呼叫 `bulk_read_timeframe(..., use_polars=True)`）。

### RP-4. Deterministic Regression Before Integration（單元先於整合）

邏輯變更必須先建立不依賴外部資料的 synthetic unit-level regression tests。
這些測試必須在任何 full-pipeline integration test 之前全部通過。
Full backtest 是確認，不是主要證明。

**合約**: 如果 deterministic regression 有 5 個 case，全部 PASS 才能進入 smoke test。

### RP-5. Fresh Baseline Chain（新鮮基線鏈）

每個 validation phase 必須與最近一次被接受的 artifact 比較，不可與歷史 snapshot 比較。
Chain 模式: `00_pre_cutover → 01_candidate → 02_candidate → ...`

規則：
- 每個 accepted candidate dir 成為下一個 phase 的 baseline
- 若基線過時（資料更新、上游 code 變更），必須重新 capture baseline 並重啟 comparison chain
- 不可硬編碼歷史 trade count 作為 source of truth
- 使用 `--output-dir` 隔離每次 run 的 artifacts

### RP-6. Trade-Level Identity Comparison（交易級身份比較）

Aggregate metric comparison（PF, Total R）不足以支持 equivalence claim。必須比較：
- **Phase 1 identity set**: `(symbol, timeframe, entry_ts, pattern_type)` 精確一致
- **Enriched identity set**: Phase 3 enrichment 後的 trade 集合精確一致
- **Per-trade derived values**: green_score, final_multiplier, weighted_r 的 max abs diff
- **Post-gate identity set**: GS gate 過濾後的 trade 集合精確一致

任何無法解釋的 trade-level diff 都是 failure，不是 policy waiver。

### RP-7. Machine-Readable Artifacts（機器可讀產物）

每次 validation run 必須 emit 結構化 JSON/parquet artifacts。Comparison 必須基於這些 artifacts 執行 scripted comparison，不可從 log output 解析。

必要 artifacts:
- `summary.json`: 各 phase 的 headline metrics + 使用的 config
- Per-trade artifact (`.parquet`): trade_key + derived values
- `comparison.json`: 比較結果 + verdict

Log scraping 脆弱且不可重現。

### RP-8. Dispatch-Path Tests（調度路徑測試）

當系統有 default dispatch logic（如 flag-based engine selection），測試必須呼叫 **public/default dispatcher**，不只是底層 helper。
Helper 可能完美運作，但 dispatcher routing 錯誤。

**必要測試**: `dispatch.{component}.default_false_matches_explicit_{old}` + `dispatch.{component}.default_true_matches_explicit_{new}`

### RP-9. No Soft-Pass for Equivalence Claims（等價聲明無模糊通行）

對於 engine-equivalence 或 infrastructure-swap claims，不存在 tolerance window。
Output 要麼在 floating-point tolerance 內精確匹配，要麼不匹配。

禁止：
- `≤ 5 trades different → auto-pass`
- `PF within ±0.01 → pass with note`
- 任何未調查的 diff 自動通過

每個 diff 必須被調查並解釋（如 float boundary 的 rounding behavior）。

### RP-10. Explicit Callsite Audit Before Contract Change（契約變更前的呼叫點審計）

在改變 constructor/API 契約（如翻轉 dataclass default）之前，必須執行 repo-wide 審計：

```bash
rg -n "TargetClass\\(" scripts core
```

將每個 callsite 分類為以下之一（記錄在 audit doc 中）：
- `production-like`: 必須遷移至新 API
- `explicit full-config`: 可保留（每個相關欄位都有明確設定）
- `intentional clean/self-contained research`: 可保留但必須文件記錄

**在所有 callsite 被分類之前，不可翻轉契約。**

---

## ▍Data Pipeline Implementation Patterns（DP-1 ~ DP-10）

> 源自 USS Data Warehouse 實作過程中 3 輪 agent 審查（architect / performance / DBA / data-engineer / database-optimizer / CLI developer / debugger / python-reviewer）發現的 21 個 issue 歸納。
> 適用於所有 data pipeline、ETL/ELT、資料倉儲、批次下載系統的 implementation plans。
> 核心理念：每個在 USS 中發現的 bug 都可以用一條明確規則在 SDD 階段預防。

### DP-1. Exception Logging 必須含 exc_info（錯誤日誌堆疊追蹤）

所有 `logger.error()` 呼叫必須加 `exc_info=True`，否則堆疊追蹤永久遺失。

- `logger.warning()` 可省略 `exc_info`（重試中的預期失敗）
- `logger.error()` **禁止省略** `exc_info=True`
- 尤其是 retry loop 的最終失敗、batch loop 的 per-item 失敗、re-raise 前的 log

**反例（USS Bug #5）**：`download_single` 最終失敗的 `logger.error` 缺少 `exc_info=True`，導致 yfinance 內部的 Arrow error chain 無法追溯。

**規則**：SDD §14 Code checklist 必須包含：`grep -n "logger.error" uss/ | grep -v "exc_info"` 應為空。

### DP-2. CLI Exit Code 三態契約（Success / Partial / Fatal）

每個 CLI command 必須回傳結構化 exit code：

| Code | 語義 | 觸發條件 |
|------|------|---------|
| `0` | 全部成功 | 所有 symbol/item 處理完畢，無 failure |
| `1` | 部分失敗 | 至少一個 symbol/item 的 status 為 failed/truncated |
| `2` | 致命錯誤 | 前置條件不滿足（universe missing, network unreachable, disk full） |

**禁止模式**：

```python
# 錯誤：丟棄 return value，永遠 return 0
dl_run(symbols, force=True)
return 0

# 正確：檢查 state 並決定 exit code
state = dl_run(symbols, force=True)
failed = sum(1 for v in state.values() if v.get("status") in ("failed", "truncated"))
return 1 if failed > 0 else 0
```

**反例（USS Bug #1-3）**：`cmd_refresh`、`cmd_retry`、`cmd_update` 丟棄 `dl_run()` 的 return value，無論多少 symbol 失敗都回傳 exit 0。CI/cron 無法偵測到部分失敗。

**規則**：SDD §9 CLI 設計中，每個 command 必須標註其 exit code 語義。Code review 必須驗證每個 `return` path 是否正確映射到 0/1/2。

### DP-3. Atomic Write 完整性（所有寫入路徑無例外）

「原子寫入」原則不是建議，是**所有 I/O 路徑的硬性約束**。任何將資料寫入磁碟的函數都必須：

1. 寫入 `tmp/` 下的 UUID 命名暫存檔
2. 驗證暫存檔可讀取
3. `os.replace(tmp, target)` 原子 rename
4. `try/finally` 確保失敗時清理 tmp 檔

**特別注意**：

- `sink_parquet()` **不是** atomic — 它直接寫入 target path。必須手動加 tmp → rename wrapper。
- `write_text()` / `json.dump()` 也必須遵守 — 包括 `download_state.json`、FTP cache file。
- tmp 檔名必須包含 UUID（避免多 process 碰撞），不可用固定名稱。

**反例（USS Bug #2, #4）**：
- `consolidator.py` 的 `sink_parquet()` 直接寫入 target，中斷時留下 corrupt file。
- `universe.py` 的 FTP cache 用固定 tmp 名稱，兩個 process 同時跑會互相覆蓋。

**規則**：SDD §2 原則中標記「原子寫入」時，必須在 §14 Code checklist 加入：
```
- [ ] 所有 .write_parquet() / .sink_parquet() / .write_text() / json.dump() 呼叫都經過 atomic write pattern
- [ ] tmp 檔名含 UUID（grep "uuid" uss/ 確認）
- [ ] 失敗時 tmp 檔被清理（try/finally pattern）
```

### DP-4. Config Single Source of Truth — 禁止跨模組重複常數

所有閾值、預設清單、magic numbers 必須定義在 `config.py` 的一個位置。其他模組**禁止**定義自己的 default 常數，即使值相同。

**禁止模式**：

```python
# config.py
class FilterConfig:
    exclude_types = ("etf", "adr", "warrant")

# filters.py — 禁止：重複定義，且可能與 config 不同步
_DEFAULT_EXCLUDE_TYPES = ("etf", "adr", "warrant", "right")
```

**正確模式**：

```python
# filters.py — 使用 config 作為唯一來源
from config import FilterConfig
types = exclude_types or FilterConfig().exclude_security_types
```

**反例（USS Bug #1）**：`filters.py` 定義了自己的 `_DEFAULT_EXCLUDE_TYPES`（含 etf/adr），但 `FilterConfig` 的 `exclude_security_types` 缺少 etf/adr。`apply_all_filters()` 走 config 路徑 → ETF/ADR 未被排除，與 SDD 規格矛盾。

**規則**：Code review 必須執行 `grep -rn "= (" uss/ --include="*.py" | grep -v config.py` 檢查是否有 tuple/list 常數定義在 config.py 以外。

### DP-5. State Schema 契約化（持久化欄位必須預先定義）

任何 JSON/parquet state file 的 schema 必須在 SDD 中**精確定義每個欄位名、型別和語義**。實作時不得自行發明新欄位或省略既有欄位。

```json
// SDD 定義的 schema
{
  "AAPL": {
    "status": "ok | failed | no_data | truncated",
    "last_date": "2026-03-15",     // ← 必須寫入
    "rows": 6200,
    "error": null
  }
}
```

**禁止模式**：

```python
# 錯誤：省略 SDD 定義的 last_date 欄位
state[sym] = {"status": "ok", "rows": len(df), "updated_at": _now_iso()}

# 錯誤：自行新增 SDD 未定義的欄位
state[sym] = {"status": "ok", "rows_added": 2, "fallback": True}
```

**反例（USS Bug #4）**：`download_state.json` 的 SDD schema 定義了 `last_date`，但 downloader 寫 state 時從未填寫此欄位。`cmd_status` 讀取 `last_date` 時永遠得到 `None` → 顯示 "N/A"。

**規則**：SDD §4（資料模型）中定義的 metadata schema 是**契約**。Code review 必須驗證：
```
- [ ] 每個 state 寫入點的欄位集合 = SDD 定義的欄位集合（不多不少）
- [ ] 每個 state 讀取點引用的欄位都存在於寫入邏輯中
```

### DP-6. Silent Data Truncation Detection（靜默截斷偵測）

從外部 API（Yahoo Finance、Polygon、FTP）下載資料時，必須防範**HTTP 200 + 截斷資料**的靜默失敗模式。

偵測公式必須基於**資料的實際日期範圍**，而非請求的日期範圍：

```python
# 錯誤：用請求的 start date 計算 expected rows
# 2010 年上市的股票 vs start=2000-01-01 → 永遠被判為 truncated
expected = (end - date.fromisoformat(start)).days * 252/365

# 正確：用資料實際最早日期
actual_first_date = df["date"].min()
expected = (end - actual_first_date).days * 252/365
```

**額外防線**：
- 歷史不足 N 天（如 90 天）的 symbol → 跳過檢查（heuristic 不可靠）
- 偵測到截斷時標記 `status="truncated"`，不標記 `"ok"`
- 提供 `retry --status truncated` 修復路徑

**反例（USS silent throttle false positive）**：初版用請求的 `start=2000-01-01` 計算 expected rows（~6609），但 9692 個 2000 年之後上市的股票被誤判為 truncated。改用 `df["date"].min()` 後 false positive 歸零。

### DP-7. Merge/Dedup 語義明確化

任何涉及 `concat + unique/dedup` 的資料合併邏輯，SDD 必須明確規定：

1. **Concat 順序**：`[existing, new_data]` 或 `[new_data, existing]` — 影響 `keep="last"` 語義
2. **Pre-dedup**：新資料本身可能含重複（如 API 回傳同日期多筆），合併前必須先對 new_data 去重
3. **Keep 策略**：`keep="first"` 或 `keep="last"` — 必須在 SDD 中明文記錄並附上理由

```python
# 正確模式（USS 最終版本）
new_df_clean = new_df.sort("date").unique("date", keep="last")  # pre-dedup
merged = (
    pl.concat([existing, new_df_clean])  # existing 在前
    .unique("date", keep="last")          # new data 在後 → keep="last" 讓新資料勝出
    .sort("date")
)
```

**反例（USS Bug #6）**：`merge_incremental` 未對 `new_df` pre-dedup。yfinance 回傳同日期多筆時，`keep="last"` 保留的是哪一筆取決於 concat 的內部順序，結果不確定。

### DP-8. CLI Argument Validation（輸入驗證）

CLI 接受的所有使用者輸入必須在 argparse 層或 command handler 開頭驗證：

| 輸入類型 | 驗證 | 反例 |
|---------|------|------|
| ISO date (`--start`) | `date.fromisoformat(value)` + `ValueError` catch | `--start 2000/01/01` 傳到 yfinance 產生混亂錯誤 |
| 逗號分隔列表 (`--status`) | `.split(",")` 後每個 token `.strip()` | `"failed, truncated"` 因空白不 match |
| Enum-like values | 驗證值在有效集合中 | `--status ok` 靜默重試零 symbol |

**規則**：SDD §9 CLI 設計中，每個 flag 必須標註：
- 型別（str/int/date/enum）
- 有效值範圍
- 無效值時的行為（error message + exit 2）

### DP-9. Refresh State 保護（失敗不覆寫成功狀態）

當 `refresh` / `full re-download` 操作失敗時，**禁止覆寫先前成功的 state 紀錄**。

原則：refresh 是「試著更新，成功就覆寫，失敗就保留舊的」，不是「全部清空重來」。

```python
# 錯誤：失敗時覆寫已有的 ok state
state[sym] = {"status": "failed", "error": str(exc)}  # 舊的 last_date, rows 永久遺失

# 正確：失敗時保留 refresh 前的 state
old_state = state.get(sym, {})
if error:
    # 保留舊 state，僅更新 last_refresh_error
    state[sym] = {**old_state, "last_refresh_error": str(error), "last_refresh_at": _now_iso()}
else:
    state[sym] = {"status": "ok", "rows": len(df), "last_date": ..., "updated_at": _now_iso()}
```

**反例（USS Bug #4 from CLI review）**：`downloader.run(force=True)` 在 refresh 路徑下，對失敗 symbol 寫入 `{"status": "failed"}`，覆蓋了先前的 `{"status": "ok", "last_date": "2026-03-15", "rows": 6589}`。用戶以為資料丟失，實際上磁碟上的 parquet 仍然完好。

### DP-10. 文件與程式碼同步（Docstring / Comment 即時更新）

當 config 值變更時（如 `compression_level: 3 → 9`），**所有引用該值的 docstring 和 comment 必須同步更新**。

**檢查方法**：

```bash
# 找出所有硬編碼舊值的 comment/docstring
grep -rn "compression_level.*3\|level 3\|level=3" uss/ --include="*.py"
```

若任何結果出現在 comment/docstring 中但 config 已改為 9 → 標記為 stale comment。

**反例（USS Suggestion #4）**：`storage.py` docstring 寫 `compression_level=3`，`consolidator.py` module docstring 也寫 `compression_level=3`，但 `config.PARQUET_COMPRESSION_LEVEL` 已改為 9。未來維護者會被 stale comment 誤導。

**規則**：SDD §14 Audit checklist 加入：
```
- [ ] 所有 docstring/comment 中的硬編碼數字與 config.py 一致
```

---

## ▍Test Scenario Coverage Patterns（TS-1 ~ TS-5）

> 源自 USS Data Warehouse 的 ChatGPT 交叉審查。4 個 bug 在 218 tests 全綠的情況下被發現，根因是**測試 scenario 的系統性盲區**。
> 適用於所有 SDD 的 §14 test checklist 設計。
> 核心教訓：218 tests pass 不代表正確，只代表測試覆蓋了你想到的 scenario。

### TS-1. 測 Action，不只測 Detection

偵測機制（detection）和對偵測結果的反應（action）是兩個獨立的正確性路徑。測試必須**分別覆蓋**。

| 層次 | 測試目標 | 反例 |
|------|---------|------|
| Detection | 偵測函數是否回傳正確結果 | `_check_silent_throttle()` 回傳 `True` ✅ |
| **Action** | 偵測後系統是否執行正確動作 | 偵測到 truncated 後**是否跳過寫入** ❌ 未測 |

**USS 反例**：`_check_silent_throttle` 有 4 個測試驗證它能正確偵測截斷。但沒有任何測試驗證「偵測到截斷後 `run()` 不呼叫 `write_symbol()`」。結果：偵測正確但 action 錯誤 — 截斷資料覆寫了完整歷史。

**規則**：每個防護性 detection（throttle check、schema validation、duplicate detection），SDD §14 test checklist 必須有對應的 action test：

```
- [ ] detection 函數正確偵測異常情況
- [ ] detection 為 True 時，caller 執行正確 action（不寫入 / 不覆寫 / raise / 標記）
- [ ] detection 為 False 時，caller 正常執行（不誤攔）
```

### TS-2. 測 Side Effect，不只測 Return Value

函數的 return value 和它對外部世界的 side effect 是兩個獨立的正確性面向。

| 層次 | 測試目標 | 反例 |
|------|---------|------|
| Return value | 函數回傳正確結果 | `build_consolidated()` 回傳空 DataFrame ✅ |
| **Side effect** | 函數對磁碟/state/外部系統的影響是否正確 | 回傳空 DF 時**是否刪除過時的 snapshot** ❌ 未測 |

**USS 反例**：`test_empty_dir_returns_empty` 驗證回傳值是空 DataFrame（✅），但沒有任何測試驗證「既有的 `consolidated.parquet` 是否被刪除」。結果：函數回傳正確但磁碟上留著過時資料，下游繼續讀取舊 snapshot。

**規則**：每個有 side effect 的函數（寫入/刪除/修改檔案、更新 state），SDD §14 test checklist 必須有：

```
- [ ] 正常路徑：side effect 正確（檔案已寫入 / state 已更新）
- [ ] 異常路徑：side effect 正確（檔案未被破壞 / 過時產物已清除 / state 保留舊值）
- [ ] 冪等性：重複執行結果一致
```

### TS-3. 測 Integration（Caller），不只測 Feature（Callee）

功能（feature）在 callee 中正確實作不代表 caller 正確使用它。

| 層次 | 測試目標 | 反例 |
|------|---------|------|
| Feature | callee 的功能正確運作 | `atomic_write_parquet(validate_schema=True)` 能拒絕壞 schema ✅ |
| **Integration** | caller 是否正確傳入參數啟用功能 | `write_symbol()` 呼叫時**是否開啟 `validate_schema=True`** ❌ 未測 |

**USS 反例**：`atomic_write_parquet` 的 `validate_schema` 參數有完整測試。但 `write_symbol()` 呼叫它時傳了 `validate_schema=False`（預設值），導致壞 schema 資料可以寫入倉庫。config.py 明確宣告「所有寫入前必須驗證」但測試沒有驗證 caller 是否真的開啟了這個 flag。

**規則**：每個有 safety flag 的函數，SDD §14 test checklist 必須有 integration test 驗證**所有 caller 都正確啟用**：

```
- [ ] callee 的 safety feature 正確運作（unit test）
- [ ] 每個 production caller 都啟用 safety feature（integration test）
- [ ] 繞過 safety feature 的路徑必須有明確 comment 說明理由
```

### TS-4. 測 Read Path，不只測 Write Path

資料的寫入（write）和讀取（read）可能使用不同的 schema/contract。測試必須驗證**完整的 round-trip**。

| 層次 | 測試目標 | 反例 |
|------|---------|------|
| Write | 寫入時欄位正確 | `downloader.run()` 寫入 state 含 `last_date` ✅ |
| **Read** | 讀取端能正確取用所有欄位 | `cmd_status` 讀取 `last_date` 時**舊 state 缺少此欄位** ❌ 未測 |

**USS 反例**：上一輪修正在 `run()` 中加了 `last_date` 欄位寫入。測試驗證新寫入的 state 含有 `last_date`（✅）。但 11,864 筆舊 state 沒有此欄位，`cmd_status` 讀取時得到 `None` → 顯示 "N/A"。**測了 write 沒測 read，更沒測 migration。**

**規則**：每個 schema 變更（新增/刪除/改名欄位），SDD §14 test checklist 必須有：

```
- [ ] 新 schema 正確寫入
- [ ] 讀取端能處理新 schema 資料
- [ ] 讀取端能處理舊 schema 資料（向後相容 / graceful degradation）
- [ ] migration 函數能將舊 schema 升級為新 schema
```

### TS-5. Destructive Test Triad（破壞性三聯測試）

對於每個「保護性邏輯」（防止資料丟失/覆寫/損壞的邏輯），必須有一組**三聯測試**（triad）：

```
Test A（正常路徑）：保護性邏輯未觸發 → 正常操作完成
Test B（觸發路徑）：保護性邏輯觸發 → 資料被保護（不覆寫 / 不刪除 / 不損壞）
Test C（驗證路徑）：觸發後既有資料仍然完整可讀
```

**USS 反例**：

| 保護邏輯 | Test A ✅ | Test B ❌ | Test C ❌ |
|---------|----------|----------|----------|
| Truncation detection | 正常下載成功寫入 | 截斷後不覆寫 | 截斷後舊檔案仍可讀 |
| Schema validation | 正確 schema 寫入成功 | 錯誤 schema 被拒絕 | 拒絕後磁碟無殘留 |
| Atomic write | 正常寫入成功 | 寫入中斷不損壞 | 中斷後舊檔案仍完整 |

所有三聯必須存在。缺少 Test B 或 Test C 等於沒有測試保護邏輯。

**規則**：SDD §14 test checklist 中，每個 guard/protection/validation 邏輯旁必須標註：

```
- [ ] Guard: [描述]
  - [ ] Test A: 正常路徑通過
  - [ ] Test B: 觸發路徑，資料被保護
  - [ ] Test C: 觸發後既有資料完整
```

---

## ▍適用範圍

本標準適用於所有 **research SDD**（回測實驗設計文件）。

以下類型文件不要求完整 14 段，但仍須遵守 10 條永久規則中適用的部分：
- Refactoring SDDs（如 phase-d-scanner-architecture）→ 不需 validation modules，但需 §6 pipeline contract
- Design documents（如 agent-team-design）→ 不需 matched baseline，但需 §1 + §3
- Production implementation plans → 不需 §2 contamination catalog，但需 §14 checklists + RP-1~RP-10 適用部分 + DP-1~DP-10 適用部分
- Data pipeline / ETL plans → 必須遵守 DP-1~DP-10（exception logging, exit codes, atomic write, config SSOT, state schema, truncation detection, merge semantics, CLI validation, refresh state protection, doc sync）
- 所有 SDD 的 §14 test checklist → 必須遵守 TS-1~TS-5（action vs detection, side effect vs return, caller vs callee, read vs write, destructive triad）
- Migration / cutover plans → 必須遵守 RP-3~RP-9（dependency order, fresh baseline chain, trade-level comparison）

---

## ▍變更紀錄

| 日期 | 版本 | 變更 |
|------|------|------|
| 2026-03-12 | v1.0 | 初版。從 27 份 SDD review + G2 30m SDD v2 gold standard 提煉。 |
| 2026-03-12 | v1.1 | 新增 CP-1~CP-4 特徵化研究必備面板。源自 Fat-Tail Characterization methodology review。 |
| 2026-03-15 | v1.2 | 新增 RP-1~RP-10 Rollout Plan Design Patterns。源自 P0-fix Eligibility-First + Polars Cutover Substrate-First plan design review。適用範圍擴展至 migration/cutover plans。 |
| 2026-03-17 | v1.3 | 新增 DP-1~DP-10 Data Pipeline Implementation Patterns。源自 USS Data Warehouse 實作的 3 輪 agent 審查（21 issues → 10 rules）。適用範圍擴展至 data pipeline/ETL plans。 |
| 2026-03-17 | v1.4 | 新增 TS-1~TS-5 Test Scenario Coverage Patterns。源自 USS ChatGPT 交叉審查（218 tests 全綠但 4 bugs 未抓到）。揭示系統性測試盲區：detection vs action、return vs side effect、feature vs integration、write vs read、destructive triad。適用於所有 SDD §14 test checklist。 |

