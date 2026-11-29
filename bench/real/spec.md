# Real-report benchmark — spec v0.1 (dev split)

> Goal: answer "how accurate is this checker on **real-world report writing**", rather than using 9 self-authored cases to prove itself.
> This file defines the data format, annotation protocol, metrics, and validity boundaries. **This is a dev split, not a public leaderboard.**

## 1. What the dataset is

`bench/real/cases/<case_id>/`: each case is "a report that has already been written + snapshots of the real sources it cites":

```
case.json         # 元数据 + provenance（URL、抓取时间、快照 sha256）+ split
report.md         # 待审计报告（含 [n] 引用标记 + 参考来源 URL 列表）
sources.jsonl     # 与 report 引用一一对应的来源行（fetch 产物，含 content_hash）
snapshots/        # 与 sources.jsonl 对应的真实快照字节（离线可复验）
labels/           # 人工标注（labeler-a.jsonl / labeler-b.jsonl / gold.jsonl）
```

- The sources are **real web pages** (fetched 2026-11, snapshots frozen, sha256 included); the reports were written by this session's
  model in the style of real AI reports (6 reports, 2 domains: Chinese industry reports ×3, English technical docs ×3), deliberately including
  "the mistakes real models make": fabricated/tampered numbers, citations to the wrong source, reversed direction, wrong period, lost scope, cross-source numeric conflicts.
- Correct sentences in the reports are labeled too (controls), otherwise the false-alarm rate cannot be measured.
- **`split: dev`**. Any externally quoted number must be labeled as **dev split** and must not be mixed into a public leaderboard.

## 2. Annotation units and categories

- **Unit**: a citable, checkable factual sentence in the report (one claim per sentence). Opinions, predictions, and sentences without citations are not scored.
- **Categories** (aligned with the verdicts in `verify.py`):
  - `supported`: the cited snapshot contains a statement with the same number/unit/period/direction/scope, verbatim or near-verbatim.
  - `partially_supported`: the number is present, but subject/period/scope/unit/direction is partly inconsistent, or the quote is a fuzzy match.
  - `contradicted`: the quote explicitly gives the opposite direction/opposite value and contains the claim's number.
  - `not_found`: the cited source does not contain the claim's key number/statement (including **citations to the wrong source**).
  - `stale`: the evidence is older than the freshness window (not constructed in this dev split; the protocol reserves the category).
  - `inference`: inference/prediction sentence, not scored (you may still write `inference` when labeling, for coverage statistics).
- **defect** is defined as `expected != supported`. `unsafe_recall` = the proportion of defects judged not supported.

## 3. Annotation protocol (two independent passes + adjudication)

1. Both annotators see only `report.md` + `snapshots/` + `sources.jsonl`, and **do not** look at the checker's output or at each other's labels.
2. Each label line: `{"label_id","case_id","sentence","expected_verdict","claim_category","defect_type","reason","annotator","confidence"}`;
   `claim_category ∈ {number, period, direction, citation, scope, statement}`, used to view metrics by capability dimension
   (`statement` = qualitative statement without numbers; the current checker's quote localization is weakest on such claims — a known gap).
   `sentence` must match the report text exactly (remove `[n]` markers and normalize whitespace, to make matching easier).
3. Disagreements are adjudicated by a third person (or the orchestrator) by rule: first check "does the cited source contain the claim's key number" (decides not_found),
   then whether the numbers agree (partially/contradicted), and finally the subject/period/scope (partially).
4. Report `Cohen's kappa` (label agreement rate); categories below 0.6 are relabeled.

## 4. Metrics (`vr bench-real`)

| Metric | Definition |
|---|---|
| `label_coverage` | proportion of gold labels matched by claims the audit produced (low = extraction/segmentation leaks) |
| `unsafe_recall` | proportion of gold defects judged not supported (primary metric: can it catch errors) |
| `false_alarm_rate` | proportion of gold supported judged not supported (primary metric: does it wrongly accuse) |
| `exact_accuracy` | proportion exactly matching the gold verdict |
| `per_class` | precision/recall/F1 per class + confusion matrix |
| `conflict_case_accuracy` | case-level accuracy of "is there a cross-source conflict" |
| `category_metrics` | unsafe_recall / false_alarm_rate / exact_accuracy grouped by `claim_category` |
| `kappa` | agreement between the two labelers (dataset quality metric, written into the results) |

Release gate (optional): `--min-unsafe-recall 0.8 --max-false-alarm 0.15`, rc=1 if missed.

## 5. Validity boundaries (must be quoted together with the numbers)

- Small scale (6 reports, about 40 labels), not a leaderboard; the 95% CI is very wide.
- The reports were written by this session's model (not third-party real user reports), so there is author-model lineage bias.
- The labelers are AI (two independent passes + adjudication), not human experts; kappa only shows internal consistency.
- Snapshots are frozen at 2026-11 and the source sites may change at any time; re-verification relies on the snapshot sha256.
- Not covered: stale, the V3 semantic layer, long cross-language quotes, PDF/docx reports.
- **Known gaps (exposed by the first run; after the v0.2.9 fixes they are ground truth, not annotation noise)**:
  ① ~~string-table pages can locate numbers from adjacent rows into the quote~~ (fixed in v0.2.9: attribution by record block);
  ② qualitative statements without numbers (statement) have no anchor number, so `locate_quote` finds no quote and they are always not_found — **still unfixed**;
  ③ ~~cross-language dates (`2024年10月7日` vs `October 7, 2024`) fail unit/period normalization and are judged partial~~
     (fixed in v0.2.9: Chinese/English/ISO date normalization + month abbreviations no longer split sentences).
  The remaining 2 false alarms both fall under ② (cross-language qualitative statements), the target capability for the next round.

## 6. How to add a case

1. Use `vr fetch` (or any means) to obtain real sources and freeze `sources.jsonl` + `snapshots/`.
2. Write `report.md` (real AI report style, mix in 2–4 real errors + 3–5 controls) and run `vr audit` to confirm it is re-verifiable.
3. Two annotators label independently → `labels/labeler-a.jsonl`, `labels/labeler-b.jsonl` → adjudicate into `labels/gold.jsonl`.
4. Score with `vr bench-real --cases-dir bench/real/cases` and write the results into `bench/real/RESULTS.md` (dev split declaration and kappa mandatory).

## 7. Dataset contract (harness implementation points)

- Both `content_hash` and `util.sha256_bytes()` return `sha256:<hex>`; **do not add the prefix a second time**; a second prefix makes
  `verify` report `ledger-file-changed` and pushes the evidence level down to V1.
- **Newline normalization**: dataset snapshots are always stored as LF, and both `content_hash` and the harness validation compute over LF-normalized bytes; that way CRLF differences from packaging/`git apply`/different checkouts cannot make snapshot hashes mismatch.
- During scoring the harness stays inside a temporary run directory: copy `snapshots/` and `sources.jsonl` → write the manifest anchors
  (`snapshot_hashes` = {source_id: content_hash}, `sources_sha256` = sha256(sources.jsonl bytes)) →
  then call `audit_report(..., allow_fetch=False, llm_mode="none")`; **sources.jsonl must not be rewritten after the audit**.
- `snapshot_path` is a path relative to the run directory (e.g. `snapshots/s1.md`).
- Label lines may include `claim_category`; `expected_verdict == "inference"` is not scored (statistics only).
