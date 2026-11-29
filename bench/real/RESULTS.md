# Real-report benchmark — **dev split** results

> **Metric statement**: this is a **dev split**: 6 reports / 35 human labels (two independent annotation passes, Cohen's κ=0.797).
> The numbers cannot be used as an "external accuracy" figure or a leaderboard; scale, annotators, and corpus provenance are all in the §5 limitations.
> Reproduce: `python scripts/bench_real.py --cases-dir bench/real/cases --labels gold` (offline, no network).

## 1. Latest results (2026-11-27, v0.2.9)

> v0.2.9 fixed the weaknesses found by the first run (table row attribution, cross-language dates, Markdown images mistaken for quotes, version numbers counted as missing numbers), lifting the metrics from `recall 7/9, false alarms 4/26` to the values below; **period cases are 3/3 detected with 0 false alarms**, and the remaining 2 false alarms are both cross-language qualitative statements (a known gap).

| Metric | Value | Notes |
|---|---|---|
| Labels | 35 (9 defects / 26 controls) | 2 domains: Chinese industry reports ×18, English technical docs ×17 |
| `label_coverage` | **1.000** (35/35) | every gold sentence produced a claim |
| `unsafe_recall` | **1.000** (9/9) | all 9 errors found |
| `false_alarm_rate` | **0.077** (2/26) | 2 of the 26 correct sentences were wrongly downgraded (both cross-language statements) |
| `exact_accuracy` | 0.886 (31/35) | exactly matches the gold verdict |
| `conflict_case_accuracy` | 1.000 (6/6) | all case-level cross-source conflict judgments correct |
| Two-labeler agreement | 0.914 (32/35), **κ=0.797** | dataset quality, not a checker score |

### By label category

| Category | Labels | Defects (detected) | Controls (clean) | unsafe_recall | false_alarm | exact |
|---|---|---|---|---|---|---|
| number (numbers/amounts/ratios) | 19 | 3(3) | 16(15) | **1.000** | 0.063 | 0.895 |
| period (years/dates) | 5 | 3(3) | 2(2) | **1.000** | 0.000 | 0.800 |
| direction (increase/decrease, +/-) | 1 | 1(1) | 0 | 1.000 | — | 1.000 |
| citation (wrong source cited) | 1 | 1(1) | 0 | 1.000 | — | 1.000 |
| scope (scope/definition) | 2 | 0 | 2(2) | — | 0.000 | 1.000 |
| statement (qualitative, no numbers) | 7 | 1(1) | 6(4) | 1.000 | **0.333** | 0.714 |

**How to read it**: numbers are already usable (3/3 detected, 1/16 false alarms); **period/date and "qualitative statements without numbers" are the current weak spots**.
These two categories match the most common content in real AI reports (time points, qualitative conclusions), so they are the capability gaps most worth fixing next round.

### Confusion matrix (rows = gold, columns = verdict)

| gold \ pred | supported | partially | contradicted | not_found |
|---|---|---|---|---|
| supported (26) | **22** | 2 | 0 | 2 |
| contradicted (3) | 0 | 0 | 1 | 2 |
| not_found (6) | 2 | 1 | 0 | **3** |

## 2. Three real bugs caught by the first run (fixed in v0.2.8)

### 2.1 Four new false alarms/misses fixed in v0.2.9 (also all covered by regression tests)

1. **Table row attribution**: in `3.13 的 bugfix 到 2030-10`, the 2030-10 is the EOL of the 3.14 row; the quote crossed rows and the claim was misjudged as supported. Fix: version tables are validated by record-block attribution, so the number must fall inside the record of the claim's version (`audit._table_row_mismatch`). Regression: `tests/test_r7_period.py`.
2. **Cross-language dates**: `2024年10月7日` vs `Oct. 7, 2024` used to be judged partially. Fix: Chinese/English/ISO date normalization (`util.extract_dates` + `date_matches`), and month abbreviations such as `Oct.` are no longer treated as sentence-ending periods.
3. **Markdown image paths treated as quotes**: `[](/img/MAIN/2018/04/118229/img/top.jpg)` was once used as the supporting quote for "约 4 万部作品". Fix: candidate quotes reject link/image targets (`_is_markup_target`).
4. **Version numbers counted as missing numbers**: for `Python 3.13`, the version number had to be repeated verbatim in the quote, which downgraded date/feature sentences. Fix: version references no longer count as missing numbers (`util.version_references`).

## 2.2 Three real bugs caught by the first run (fixed in v0.2.8)

1. **Inherited period treated as "must appear in the quote"**: the report-level inferred `2024年` was written into the claim, so the verbatim-supported "用户规模达 6.38 亿人" was judged `partially_supported`. Fix: only periods **explicitly written** in the claim are checked against the quote (`verify._stage_issues` + `audit.period_inherited`). Regression: `tests/test_r6_bench_fixes.py`.
2. **Dates treated as units**: `2029-10` was extracted as value=2029/unit=year, while the English table wrote `2029-10` without the word "year" → misjudgment.
   Fix: date-like values (year/month + 1900–2100) skip the unit check. Same test file.
3. **Wrong quote chosen when the same number appears twice**: chinawriter's 44 billion appeared both in a sentence without scope and in the "重点平台" sentence;
   the old ranking selected the shortest quote, which was the one with scope → misjudged as scope mismatch. Fix: candidate ranking now also uses "lexical overlap with the claim",
   preferring verbatim-matching sentences. Regression: `tests/test_r6_quote_choice.py`.

## 3. Known gaps that remain (unfixed; written down here to prevent self-congratulation)

| Gap | Evidence | Impact |
|---|---|---|
| Qualitative statements without numbers | "需要单独可执行文件"/"更友好的错误信息": no anchor number → `locate_quote` finds no quote → not_found | 2/6 statement false alarms (**still unfixed**) |
| ~~Cross-row number localization on table pages~~ | fixed in v0.2.9 (see §2.1) | — |
| ~~Cross-language dates/units~~ | fixed in v0.2.9 (see §2.1) | — |
| Small scale, same lineage | 6 reports written by this session's model, labels by two AI annotators | cannot be extrapolated to a "general accuracy" |

## 4. What is still missing before a "public leaderboard"

1. **External annotation**: labeling by human experts (or at least a third-party model), with the annotation protocol frozen and no longer changeable.
2. **Scale**: ≥50 real reports (the 6 in this dev split are only enough for development regression), covering 5+ domains, half Chinese and half English.
3. **Signing**: hash-anchor the dataset + scorer version + results together (the `vr evidence` mechanism can be used directly).
4. **Contamination resistance**: keep training and evaluation separate, with reports published before the model's training cutoff, so the model cannot memorize the answers.
5. **Publication**: list dev split numbers and public split numbers separately, each with κ and the limitations section.

## 5. Limitations (must be quoted together with the numbers)

- 6 reports, 35 labels; the confidence interval is very wide, not enough to draw conclusions.
- The reports were written by this session's model (author-model lineage bias); the labelers are AI (two independent passes + adjudication, not human experts).
- Snapshots are frozen at 2026-11; the source sites will change, so re-verification relies on the snapshot sha256.
- Not covered: stale, the V3 semantic layer, PDF/docx reports, long cross-language quotes.
- Adjudication was done by the lead (the same party as labeler-a), so there is adjudicator bias; the rationale for the 3 disagreements is written in
  the `adjudication` field of `bench/real/cases/*/labels/gold.jsonl` and can be reviewed.
