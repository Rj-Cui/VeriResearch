# Real-report benchmark (**dev split**) — usage and metric definitions

This directory implements the scorer for the **real-report benchmark (dev split)** defined in `bench/real/spec.md`:
it uses human sentence-level labels (`labels/*.jsonl`) to score what `vr audit` actually outputs on real reports.
The data format, annotation protocol, and metric definitions are specified in [spec.md](spec.md); this file only adds **how to use it**
and **the boundaries that must be quoted together with any number**.

> **Every externally quoted number must be labeled "dev split"**, and must come with the validity boundaries in §7 of this file.
> This is a small sample of 6 reports and about 35 labels, not a public leaderboard, and it must not be mixed with the
> self-authored case numbers in `bench/cases.json`; the 95% confidence interval is very wide.

---

## 1. Running a score

```bash
# 人类可读记分卡（stdout），警告/门禁原因走 stderr；退出码见 §4
vr bench-real --cases-dir bench/real/cases --labels gold

# 机器可读：stdout 只有纯 JSON（stderr 可有人类表格/警告）
vr bench-real --cases-dir bench/real/cases --labels gold --json

# 双标注原始文件（裁决前）也能跑，用于看标注一致率而非最终口径
vr bench-real --cases-dir bench/real/cases --labels labeler-a --verbose

# 门禁：不达标 rc=1
vr bench-real --cases-dir bench/real/cases --labels gold \
  --min-unsafe-recall 0.8 --max-false-alarm 0.15
```

You can also use `python scripts/bench_real.py ...` (same arguments); `vr` only dispatches subcommands.

| Argument | Description |
|---|---|
| `--cases-dir` | Root directory of cases, default `bench/real/cases` |
| `--labels gold\|labeler-a\|labeler-b` | Which label file to score against, default `gold` |
| `--json` | stdout is pure JSON; human tables/warnings go to stderr |
| `--verbose` | Print unmatched labels and verdicts that disagree with gold |
| `--min-unsafe-recall` | Lower bound for `unsafe_recall` (inclusive); rc=1 if missed |
| `--max-false-alarm` | Upper bound for `false_alarm_rate` (inclusive); rc=1 if exceeded |

**No network**: each case is audited offline in its own temporary run directory (`allow_fetch=False`,
`llm_mode="none"`); the temporary directory is deleted afterwards and no run is left on disk.

---

## 2. Data format (`bench/real/cases/<case_id>/`)

```
case.json         # 元数据 + provenance（URL、抓取时间、快照 sha256）+ split
report.md         # 待审计报告（含 [n] 引用标记 + 参考来源 URL 列表）
sources.jsonl     # fetch 产物：source_id/url/final_url/fetched_at/content_hash/snapshot_path
snapshots/        # 与 sources.jsonl 对应的真实快照字节（离线复验的唯一依据）
labels/           # gold.jsonl / labeler-a.jsonl / labeler-b.jsonl
```

Required/common `case.json` fields: `case_id`, `title`, `domain`, `language`, `split`
(must be `dev`), `expect_conflict` (optional `true/false`, feeds case-level conflict accuracy),
`report_generator`, `created_at`, plus a `sources[]` provenance array:
`{marker, source_id, url, fetched_at, snapshot, snapshot_sha256}`.
`case.json.sources` is cross-checked against `sources.jsonl` (`source_id` must exist and `url` /
`snapshot_path` / `sha256` must match); any mismatch is treated as data corruption (rc=2).

Each line of `labels/<mode>.jsonl` (spec §3 fields, with `claim_category` as a new optional field):

```json
{"label_id":"case#1","case_id":"case-x","sentence":"2024 年营收达 495.50 亿元",
 "expected_verdict":"supported","claim_category":"number","defect_type":"",
 "reason":"快照逐字","annotator":"labeler-a","confidence":"high"}
```

- `expected_verdict` ∈ `supported / partially_supported / contradicted /
  not_found / stale / inference`. **`inference` is not scored** (see §5).
- `claim_category` is optional and ∈ `number / period / direction / citation / scope /
  statement`; when missing it falls back to `uncategorized`, which only affects the `category_metrics` grouping.
- `sentence` must match the report text exactly (after removing `[n]` markers and normalizing whitespace).
- A case missing `labels/<mode>.jsonl` is **skipped with a warning on stderr** and enters no denominator;
  if every case lacks labels, rc=2 (missing labels must not be disguised as a zero score or a perfect score).

`content_hash` in `sources.jsonl` must match the **bytes actually written to disk** under `snapshots/`.
Snapshots are always written with `write_bytes`: writing with `write_text("\n")` and then hashing `text.encode()`
leaves `\r\n` in the file but `\n` in the hash on Windows, so the two can never match (this project has been bitten by it).

---

## 3. Scoring flow (inside the script)

1. `load_case()` validates `case.json` / `report.md` / `sources.jsonl` / every snapshot file and
   **recomputes** the sha256 of each snapshot for comparison with `content_hash`; anything missing or corrupt raises
   `BenchDataError` (CLI rc=2).
2. `run_case()` creates a temporary run: it copies the referenced snapshot bytes according to `sources.jsonl`,
   copies `sources.jsonl` as-is (rewriting it only if `content_hash` is not the canonical `sha256:<hex>`),
   writes `manifest.json` (`schema=veriresearch.run.v1`, `run_id=case_id`,
   `snapshot_hashes`, `sources_sha256`), and **then** calls
   `audit.audit_report(report, run_dir, cfg, allow_fetch=False, llm_mode="none")`;
   `sources.jsonl` is not rewritten after the audit. Finally `evidence.verify_pack()` checks the
   evidence anchors (all of `sources_sha256` / `manifest_snapshots` / snapshot hashes / no orphan snapshots must pass).
3. `match_labels()` matches the claims produced by the audit against labels **one-to-one**: exact match first, then containment,
   then `difflib >= 0.90`; within a stage the higher difflib score wins, and a claim is never used for two
   labels (sentence normalization = strip `[n]`, collapse whitespace, strip leading/trailing punctuation).
4. `score()` aggregates the spec §4 metrics plus the additional definitions in §5 of this file.

---

## 4. Exit codes and JSON contract

| rc | Meaning |
|---|---|
| 0 | Ran to completion with no release gate set, or the release gate passed |
| 1 | Release gate failed (`BENCH-REAL FAILED: ...` on stderr; stdout still carries the scorecard) |
| 2 | Missing/corrupt data: cases directory absent, corrupt case file, no usable labels, etc. |

With `--json`, stdout contains exactly one JSON object (`schema = veriresearch.bench-real/v1`);
no human tables or warnings are mixed in (they go to stderr). Main fields:
`split`, `labels_mode`, `n_cases`, `n_labels`, `n_defects`, `n_controls`,
`label_coverage`, `unsafe_recall`, `false_alarm_rate`, `exact_accuracy`,
`category_metrics`, `per_class`, `confusion_matrix`, `conflict_case_accuracy`,
`kappa`, `counts`, `cases[]`, `skipped_cases[]`, `unmatched_labels[]`,
`disagreements[]`, `boundary[]`.

Library calls (usable directly by an orchestrator): `load_case(case_dir) -> dict`,
`run_case(case, config, workdir=None) -> dict`,
`match_labels(claims, labels) -> {label_id: claim}`,
`score(cases, labels_mode) -> dict`; here `score` expects each case dict to carry `"run"`
(the return value of `run_case`), `"case_dir"`/`"path"`, and `"case_id"`.

---

## 5. Metric definitions (spec §4 + implementation conventions)

| Metric | Definition | Zero-denominator convention |
|---|---|---|
| `label_coverage` | gold labels successfully matched to a claim / all gold labels | 0.0 |
| `label_coverage_scored` | same as above, but the denominator only includes scored labels (excluding `inference`) | 0.0 |
| `unsafe_recall` | of the defects with `expected != supported`, the proportion judged `verdict != supported` | **1.0** (nothing to miss) |
| `false_alarm_rate` | of the controls with `expected == supported`, the proportion not judged `supported` | 0.0 |
| `exact_accuracy` | proportion exactly matching the gold verdict (denominator = all scored labels) | 0.0 |
| `per_class` | P/R/F1 + support/predicted for each verdict class | P/R/F1 recorded as 0.0 |
| `confusion_matrix` | rows = gold, columns = verdict; `<unmatched>` = no corresponding claim extracted | — |
| `conflict_case_accuracy` | proportion of cases where `expect_conflict` agrees with whether `outputs/conflicts.json` is non-empty | `null` when no case carries the label |
| `category_metrics` | unsafe_recall / false_alarm_rate / exact_accuracy grouped by `claim_category` | same as the rows above |
| `kappa` | Cohen's kappa between the two labelers (labeler-a vs labeler-b), aligned by normalized sentence | `null` when the raw files are missing |

Key conventions (all deliberately **conservative** — they do not hide errors on the checker's behalf):

- A defect **not matched to a claim** still counts as "missed" (it is in the denominator but not the numerator); a control
  **not matched to a claim** does not count as clean either (it counts as a false alarm). This is consistent with
  `scripts/bench.py`'s "only supported passes".
- The `label_coverage` denominator includes `inference` labels (spec §2 says they are there "for coverage statistics"), but
  `inference` enters no scoring metric; `n_inference` is reported together with `label_coverage_scored`.
- The `exact_accuracy` denominator is all scored labels: a gold label with no claim extracted does not count as "verdict agreement".
- The `unsafe_recall` numerator is "judged not supported", so `partially_supported` /
  `not_found` / `contradicted` / `stale` all count as "found"; only `exact_accuracy` is strictly all-correct.
- `n_defects + n_controls = n_scored`; `n_labels = n_scored + n_inference`.

---

## 6. First smoke-run record (2026-11-26, dev split; not a final conclusion)

`vr bench-real --cases-dir bench/real/cases --labels gold` on 6 cases and 35 labels
(9 defects / 26 controls / 0 inference); `--labels labeler-a` gives the same overall metrics as gold
(after adjudication two labels swapped verdict/category, which cancels out exactly; the two runs differ in `category_metrics`):

| Metric | Value |
|---|---|
| label_coverage | 1.0000 (35/35) |
| unsafe_recall | **0.7778 (7/9)** |
| false_alarm_rate | **0.1538 (4/26)** |
| exact_accuracy | 0.7429 (26/35) |
| conflict_case_accuracy | 1.0000 (6/6) |
| kappa (labeler-a vs b) | 0.7973 (n=35), clears the spec §3.4 threshold (`< 0.6` → relabel) |

By category, `number` is strongest (19 labels: recall 1.0 / false alarms 0.0625 / exact 0.89) and
`period` is weakest (5 labels: recall 0.3333 / false alarms 0.5 / exact 0.2); `statement` has
recall 1.0 but false alarms 0.3333 and exact 0.5714.

The **real capability gaps** exposed by `--verbose` (they belong to the checker's semantic layer / V3 boundary, not to the scoring logic):

1. **Cross-row / same-table mismatches**: in py313-03, "3.13 bug 修复到 2030-10" (the 3.13 row in the table
   says 2026-10; 2030-10 belongs to the 3.14 row) and "3.14 于 2026-10-09 发布" were both judged
   `supported` (gold is `not_found` for both) → 2 missed period defects; in the same case,
   "3.12 已停止安全支持" has gold `contradicted` but was judged `not_found` (still counted as found, but exact is wrong).
2. **Plain-text statements cannot be located to a quote**: py313-02's "需要单独可执行文件 / 错误信息" was judged
   `not_found` (gold `supported`) → 2 statement false alarms; py313-01's
   "free-threaded 模式默认启用" has gold `contradicted` but was judged `not_found` (still unsafe, exact is wrong).
3. **Cross-language dates**: py313-01's "2024 年 10 月 7 日" vs the snapshot's "October 7, 2024" was judged
   `partially_supported` (gold `supported`) → a control false alarm.
4. **Approximate figures**: cn-webnovel-02's "约 4 万部" has gold `supported` but was judged `partially_supported`
   → a control false alarm; "日本市场增长率 80%" (source says 180%) has gold `not_found` but was judged
   `partially_supported` (direction/number not judged strictly; still counted as found, but exact is wrong).

These numbers and gaps are the current state of the dev split; **do not tune the scoring match logic just to make the metrics look better**;
improvements belong in the checker (especially V3 semantic review), not in the scorecard.


---

## 7. Validity boundaries (must accompany any quoted number)

- Small scale: 6 reports and about 35 labels; not a leaderboard; the 95% CI is very wide.
- The reports were written by this session's model in the style of real AI reports, so there is author-model lineage bias.
- The labelers are AI (two independent passes + adjudication), not human experts; kappa only shows internal consistency.
- Snapshots are frozen at 2026-11; the source sites may change at any time, so re-verification relies on the snapshot sha256.
- Not covered: `stale`, the V3 semantic layer, long cross-language quotes, PDF/docx reports.

---

## 8. Re-verification / adding a case

- Re-verify the evidence anchors of a single run (`run_case(..., workdir=...)` keeps the run directory):
  `vr evidence verify <run_dir>`; for the anchor string use `vr evidence anchor <run_dir>`.
- To add a case, follow [spec.md](spec.md) §6: freeze snapshots of real sources →
  write a report in real style (mix in 2–4 real errors + 3–5 controls) → two independent annotation passes →
  adjudicate into `gold.jsonl` → run `vr bench-real` and write the results together with kappa into
  `bench/real/RESULTS.md` (the dev split declaration and the validity boundaries in this file are mandatory).
