# Changelog

## v0.3.2 (unreleased) — Output-layer consolidation (Phase A) + contract guards

### Added
- `scripts/ui.py`: three channels for results / machine JSON / diagnostics (`VR_QUIET` / `VR_VERBOSE`), with optional NDJSON logging via `log_event`.
- `docs/OUTPUT-CONTRACT.md`: `--json` stdout purity, exit codes, the byte-stability promise, host recommendations.
- `tests/test_ui_contract.py`: guards for channel behavior plus machine-command stdout purity (bench/gate/ci-preflight etc.).

### Changed
- JSON and error output in `gate.py` / `ci_preflight.py` now goes through `ui` (byte-identical).
- Batch migration of the 180 `print` calls in legacy modules has begun; the guard tests cover the parts not yet migrated (continues in Phase B).

## v0.3.1 (unreleased) — Cross-lingual qualitative statements + CI preflight

### Added
- **Cross-lingual qualitative statements**: new `scripts/glossary.py` (an auditable Chinese→English term bridge); for statements with no numeric anchor, `locate_quote` locates them by "main-clause window + term selection"; `verify` makes deterministic judgments from glossary + polarity:
  opposite polarity (e.g. "默认启用" vs "not enabled by default") is judged `contradicted`,
  everything else is `partially_supported` (needs V3 semantic review) — **never automatically supported**.
  Benchmark: recall 9/9, false alarms 2/26 (0.077), exact 31/35; the remaining 2 false alarms are precisely "cross-lingual statements with no term bridge".
- **`vr ci-preflight`**: local CI preflight (template structure + baseline/incremental/new-issue/host-JSON end-to-end simulation),
  READY before the first real GitHub Actions run; covered by `tests/test_r9_statement.py`.

## v0.3.0 (unreleased) — Release gate (CI/host) + incremental baseline

Turns `vr audit` from "a command" into "a gate in the release process" (the executable part of moat #3).

### Added
- **`vr gate`**: profiles (`research` / `due-diligence` / `compliance`), absolute thresholds
  (conflicts / uncited / unverified ratio / evidence level), an **incremental baseline** (only new issues and regressions block; legacy issues only warn),
  `--write-baseline`, `--strict`, three modes (block / warn / host one-line JSON),
  `--json` and `--markdown` output; missing data is always rc=2, never a silent pass.
- **CI templates**: `.github/actions/audit-gate/action.yml`, `examples/ci/audit-gate.yml` (including the evidence-pack artifact
  and the baseline update policy), `.pre-commit-hooks.yaml`.
- **Docs**: `docs/CI-GATE.md` (thresholds, baseline policy, host gate, limits); three sets of `config/gates/*.json` shipped with the package.
- **SKILL.md**: a hard rule that the gate must pass before release (read `allow_publish`; if false, do not deliver).

### Tests
- All 680 tests green (skipped=1); added 17 in `tests/test_gate.py` (absolute/incremental/strict/warn/host/markdown/rc2).

## v0.2.9 (unreleased) — Fixing the real-report benchmark's weak spots (period/table/date/quote quality)

Driven by the 4 problems exposed on the first run of the `bench/real` dev split; after the fixes, **unsafe_recall 9/9, false alarms 2/26, period class 3/3**.

### Fixed
- **Row attribution in version tables**: `3.13's bugfix is due 2030-10` (where 2030-10 belongs to the 3.14 row) is no longer judged supported —
  tables now validate number attribution per branch record block (`audit._table_row_mismatch`).
- **Cross-lingual dates**: `2024年10月7日` / `2024-10-07` / `October 7, 2024` / `Oct. 7, 2024` are compared after normalization
  (`util.extract_dates` / `date_matches`); the month abbreviation `Oct.` is no longer treated as a sentence end (which used to drop the month from the quote).
- **Quote quality**: Markdown/HTML link and image targets (e.g. `[](/img/.../top.jpg)`) can no longer serve as supporting quotes.
- **Version numbers**: version references such as `Python 3.13` no longer count as a "missing number", avoiding false downgrades of date/feature sentences.

### Tests
- All 663 tests green (skipped=1); added 8 regressions in `tests/test_r7_period.py`.

## v0.2.8 (unreleased) — Real-report benchmark dev split + 3 false-alarm fixes

### Added
- **Real-report benchmark (`vr bench-real`)**: the `bench/real/` dataset (6 reports / 35 annotations / 2 domains,
  with real web snapshots as sources and sha256 provenance), independent double annotation (agreement 0.914, Cohen's κ=0.797),
  scorer (unsafe_recall / false_alarm_rate / exact / per-class / category_metrics / conflict_case_accuracy /
  confusion matrix / disagreements), `bench/real/spec.md` and `RESULTS.md`.
  First run: unsafe_recall 7/9, false_alarm 4/26, conflicts 6/6, numeric class 3/3 detected.
- `tests/test_bench_real.py`, `tests/test_r6_bench_fixes.py`, `tests/test_r6_quote_choice.py`.

### Fixed (false alarms caught and fixed by the first benchmark run)
- A report-level **inherited period** is no longer required to appear in the quote (otherwise verbatim-supported claims were downgraded);
- **Date-typed value+unit** (2029 + 年) no longer goes through Chinese measurement-unit validation (English `2029-10` was misjudged);
- When the same number appears in several sentences, quote selection **prefers the sentence with higher lexical overlap** (the "重点平台" sentence for 440 亿 used to crowd out the verbatim-matching sentence).

### Known gaps (measured by the benchmark, not fixed, written up in `bench/real/RESULTS.md` §3)
- Locating numbers that span rows on table pages (the 3.13 bugfix row read 2030-10 from 3.14);
- Qualitative statements with no numbers and no anchor → not_found;
- Cross-lingual date/unit normalization.

## v0.2.7 (unreleased) — Evidence-pack standard + real-network baseline + wrapping up the structural subtraction

### Added
- **Evidence-pack standard (`vr evidence`)**: four subcommands `root` / `export` / `verify` / `anchor`;
  a deterministic zip (sorted, fixed timestamps, byte-identical across two exports of the same run) + `PACK.json` (per-file sha256 + pack_root);
  the offline verification chain: actual snapshot hashes vs ledger → `sources_sha256` vs manifest → manifest anchor vs ledger →
  per-file PACK.json inside the zip → optional `--expect-root` external anchor. Measured: a self-consistent whole-pack rewrite still verifies internally with rc=0,
  but yields rc=1 with the external anchor (`anchor-mismatch`). Spec in `docs/evidence-pack-v1.md` (including the threat model and a CI example).
- **Real-network behavior baseline**: `test_r5_fetch.py` + workspace `network_snapshot.py` cover 10 fixed routes
  (200/GBK/302/404/soft 404/WAF/timeout/binary/truncated/5xx retry), byte-identical across 7 runs.
- `tests/helpers.py`: shared test fixtures (make_claim/make_run/run_audit/write_verdicts).

### Changed
- **Structural subtraction**: `verify._verify_claim_impl` (265 lines / complexity 63) split into 8 phase functions;
  `llm_verify.merge_host_verdicts` (219 lines / 46) split into context/validate/merge;
  `fetch.fetch_one` (187 lines / 58) split into 8 phase functions (42 lines / 12, taking fetch.py's max complexity from 58 to 24);
  `evidence._check_contents` (187 lines / 51) split into 9 check functions.
  Max cyclomatic complexity of the whole codebase 63 → 51 → **below 50**; every step was checked for byte equivalence by `behavior_snapshot.py` (8 offline scenarios)
  and `network_snapshot.py`.
- `fanout._resolve_output`: fixes random containment misjudgments caused by the Windows `\\?\` extended path prefix
  (measured at roughly a 1/8 failure rate); added `tests/test_r5_fanout_path.py`.

### Tests
- 519 → **607** tests, all passing (skipped=1); bench still recall 11/11, false alarms 1/16, known boundaries 4/6.

## v0.2.6 (unreleased) — Third round: P2 robustness/safety/consistency

> Basis: 2026-11-25 audit report §6.3/§6.4. See `docs/R3-FIXES-2026-11.md`.
> Tests 332 → **519** (187 new in `tests/test_r3_*.py`).

### Fixed
- **Judgment engine**: `parse_date` matches the whole string (no longer truncating "2025年7月15日发布" to the start of the year; invalid dates return None);
  `quote_ratio` bounded on large snapshots (1.3MB goes from 13s → 0.11s, exact-substring semantics unchanged); negation detection uses a clause window +
  parity flipping; `contradicted` gains a "number is in the quote" threshold; full-width `％` normalized; empty-text claims → not_found;
  missing `claim_id` falls back to `c-auto-N`; empty/corrupt ledgers → a readable rc=2 error; illegal status/url formats → capped at V1.
- **Input parsing**: docx zip-bomb limits (entries / single entry / total / compression ratio); PDF Flate output and page-count limits;
  `pdftotext` is discovered only from absolute PATH directories (closing a CWD-poisoning execution surface); an HTML `<script>/<style>` state machine
  (closing tags inside strings/comments are not misdetected, unclosed ones keep the following text); mojibake detection; >256MB input rejected with a readable error.
- **Fetching/search**: a single call per agent phase + a total per-URL deadline + a 2MB stdout cap; GBK page
  meta → utf-8 → gb18030 fallback; no retry on 4xx (except 408/429) + exponential backoff; per-domain name normalization;
  `raw_html_sha256` written into ledger/manifest; discover 1MB response cap / `utf-8-sig` / engine error aggregation;
  rejection of 200 responses that are verification pages (<800 characters).
- **Artifact policy**: running `report.py` directly returns 1/0 based on unsafe and writes a Gate line; a stale V3 ledger falls back to deterministic +
  a `V3 stale` warning; `run.py report` reuses the same gate; repair candidates get subject/text-overlap thresholds,
  with `laundered`/`repaired_unsafe` counted explicitly and rc≠0; a crash leaves no half-written artifacts.
- **CLI/config/packaging**: global `--root`; `last_root` added to the resolution chain; `find_run` validates and reports cross-root ambiguity;
  `fetch.retries/per_domain/max_parallel` wired up, `verification.level=V1` genuinely takes effect, other keys listed under
  `_reserved`; built-in `DEFAULT_CONFIG` + `data-files` packaging of config/schemas + a CI install smoke test;
  `build_hosts --check` (LF, no absolute paths, reproducible); version 0.2.6.
- **Subject awareness**: `locate_quote` adds subject-token scoring/conflict marking (company A's number no longer supports a claim about company C);
  cross-source auto-match ranks by coverage/subject/lexical similarity; `verify` consumes `quote_subject_mismatch`;
  `audit`'s HTML input now goes through ingest.

### Tests
- All 519 tests passing (skipped=1); bench recall 11/11, false alarms 1/16, known boundaries 4/6.

## v0.2.5 (unreleased) — Post-audit P1 fixes (judgment correctness / fetching / V3 backfill / gate)

> Basis: 2026-11-25 audit report §6.2. See `docs/P1-FIXES-2026-11.md`. Regression tests 219 → **332**.

### Fixed
- **English reports**: support `.`/`!`/`?` sentence splitting (protecting decimals/abbreviations/URLs/domain names) and recognize units such as `billion/million/trillion/percent`;
  unqualified decimals/large integers also count as strong numbers; multi-fact splitting no longer silently drops chunks that contain numbers
  (measured: a `495.50 billion` fact once vanished from the ledger).
- **Citation parsing**: `[1,2]` checks every cited source (no more false "wrong source" reports); `[1-3]` is expanded;
  `【1】` and the post-period `。[1]` are attributed correctly; multi-fact chunks inherit the whole sentence's citations (no more false "uncited" reports).
- **Direction/wording judgment**: mixed-direction quotes no longer switch off the direction check (judged by number proximity, and downgraded to
  `partially_supported` when undecidable); completed the word lists for `涨价/降价/零增长/减亏` and introduced `flat`; short claims
  are no longer exempt from the wording check (`营收500亿` vs `净利润500亿` is no longer supported).
- **Chinese numerals**: normalization preserves the value (`30万亿` no longer becomes 300, `百分之十二点五` → 12.5%, `亿万` unchanged);
  `万亿` added to the unit table.
- **Periods**: support `2024年1月`, `2024年1—6月`, `上半年`, `Q1`, `H1`, `2024-07`;
  different months are no longer treated as the same period and falsely reported as scope conflicts.
- **Fetching**: `sources.jsonl` concurrent writes are locked (thread lock + cross-process lock file) and written atomically; a subprocess timeout kills the whole
  process tree (`util.run_capture`); error-page/soft-404 markers expanded and applied to `status unknown`; URL control-character
  injection blocked; RSS/Atom/XML/CSV/Markdown accepted as text; `max_bytes` truncation on UTF-8 boundaries.
- **V3 backfill**: bad lines reject the whole file (`--allow-partial` keeps the old behavior); duplicate `claim_id` rejected;
  a verdict must carry `claim_sha256` (bound to the pack, so cross-run/old-pack/out-of-pack verdicts are rejected); BOM tolerance;
  the openai backend connects directly by default (respecting `fetch.use_proxy`); sequential backfill from multiple subagents becomes cumulative merging.
- **CLI/config**: environment variables take precedence over `config/local.json` (consistent with the README); type errors in `local.json`
  no longer traceback; partial source failure in `vr run` → rc=1 + `completed_with_issues`; non-UTF-8 consoles no longer crash.
- **Bench/CI**: `bench/cases.json` gains a `meta` gate (changing expectations exits 1); the false-alarm definition tightened to strict
  supported (`0/16` → **`1/16`**, with cross-lingual partially_supported controls counted as false alarms); test and benchmark
  dates relativized (no longer guaranteed red by 2027-08); CI drops `|| true`, adds `PYTHONUTF8`, and adds a CLI smoke test and
  `bench --write` validation.

### Added
- `tests/test_p1_english.py`, `test_p1_audit_refs.py`, `test_p1_judgment.py`, `test_p1_fetch.py`,
  `test_p1_llm.py`, `test_p1_cli.py`, `test_p1_bench.py`, `test_cli_e2e.py` (113 in total).
- `docs/P1-FIXES-2026-11.md`.

## v0.2.4 (unreleased) — The 7 post-audit P0 fixes

> Basis: the independent 2026-11-25 audit (7 parallel tracks + end-to-end measurement). The principle is "don't loosen the promises, just keep them":
> when the evidence is unavailable, downgrade rather than keep handing out supported / V2 / V3. See `docs/P0-FIXES-2026-11.md`.

### Fixed
- **SSRF (P0)**: `fetch`'s 302 redirects are now re-validated hop by hop; non-http(s) redirects such as `ftp` and
  intranet/loopback targets are always rejected; the response `final_url` is validated once more.
- **Quote forgery (P0)**: `quote_match="exact"` holds only for a **contiguous substring** after normalization; fuzzy (≥0.9)
  is downgraded to `partially_supported` + V1 and no longer judged supported.
- **hash anchoring (P0)**: the manifest anchor state participates in the evidence level (no anchor / ledger file modified → V1 max);
  `manifest.sources_sha256` is now validated (previously written but never read).
- **V3 (P0)**: backfill recomputes snapshot hashes and anchors; V3 is granted only when the deterministic layer is V2; claims whose snapshot is invalid
  go into `jobs.json.blocked` instead of entering the review pack with an empty excerpt.
- **Gate/exit codes (P0)**: `vr audit`, `scripts/audit.py`, `run.py audit` merged into a single implementation;
  `partially_supported` / partial source failure → exit 1; unable to verify → exit 2 (previously 0 / 1).
- **Year-like numbers (P0)**: `2024亿元`, `2023万辆` are no longer treated as "years" and dropped along with the sentence;
  4-digit numbers with a non-year unit are handled as amount/quantity.
- **`--run` data corruption (P0)**: research-mode runs refuse in-place re-runs by default (exit 2, needs `--in-place`), and no longer
  overwrite their `claims.verified.jsonl` / `verification.*` / manifest counts.

### Added
- `tests/test_p0_regressions.py` (19 tests) pins each of the 7 P0s above.
- `docs/P0-FIXES-2026-11.md`: fix notes, behavior changes, and the items still open.

### Tests
- 200 → **219** tests, all passing (skipped=1); `bench.py` still 11/11; 1/16 after the false-alarm definition was tightened (see v0.2.5).

## v0.2.3 (2026-11-24) — Using the host agent / subagent as the V3 verifier

### Added
- **Host review mode (host mode, zero API key)**: `vr audit --llm host` generates
  `llm-verification/host/pack.md` (with the per-claim prompt and the strict output contract) and an empty
  `verdicts.jsonl`; the host agent or a subagent it spawns reads the pack, writes the JSONL verdicts,
  then backfills them with `vr verify-host --run <id> --verdicts <file>` (or `audit ... --verdicts`).
  - The review pack lists **every fact claim** by default: the deterministic layer cannot know which `supported` claim is actually wrong
    (e.g. a reversed "A > B"). `--only-unsafe` narrows it to uncertain items only.
  - Strict validation: unknown `claim_id` / illegal verdict / bad JSON are rejected and counted;
    a missing claim keeps its deterministic conclusion and is marked `llm_verdict=skipped`; only a **stricter** verdict overrides the deterministic conclusion.
- When no external verifier is configured, `--llm auto` **automatically generates a host review pack** and marks audit.md as "awaiting backfill",
  instead of silently skipping V3.
- Measured: with a reversed comparison (source "A 120 > B 100", report "B 100 > A 120"),
  the deterministic pass judges `supported` while the host V3 review judges `contradicted`; evidence pack in
  `runs/20261124-224318-host-v3-demo/`, write-up in `bench/RESULTS-semantic.md`.
- `vr verify-host` command (new mapping in `cli.py`).

### Changed
- V3's positioning is now explicitly "the host agent is the verifier": the local model runs through the DeepSeek Harness account-based provider,
  with no plaintext API key available for direct calls; subagents inherit the current session's model and are isolated from the writer's context, satisfying writer ≠ judge.
- Docs: SKILL.md / README / docs/AUDIT-2026-11.md §11 gain the host review protocol and its boundaries.

### Tests
- 194 → **200** (new `tests/test_host_verify.py`: pack generation, verdict backfill flipping,
  bad-line rejection, retention of missing claims, `--only-unsafe` narrowing).

## v0.2.2 (2026-11-24) — Closing the last loop

### Added
- **V3 independent semantic review wiring**: `vr audit --llm auto|none|command|openai`.
  `auto` runs only when a verifier is configured; when it does not run, `outputs/audit.md` explicitly states
  "V3 did not run + why + how to enable it" and never pretends it ran. When the LLM is more lenient than the deterministic layer it does not override the deterministic conclusion,
  and a crashed verifier command does not affect the audit itself.
- **PDF / Word input**: new `scripts/ingest.py`. docx uses the standard library (zip + XML);
  the PDF backend degrades `pypdf → PyPDF2 → PyMuPDF → pdfminer → pdftotext → built-in stdlib`.
  CJK/CID encodings and scanned pages fail honestly at "readable ratio <30%" with suggestions instead of emitting garbled text.
- **Repair loop**: `repair.py` generates 0–3 rewrite candidates per problematic claim (quotes are always verbatim slices of the snapshot);
  `--apply safest|aggressive` applies one and then automatically re-runs deterministic verification, writing `claims.repaired.jsonl`,
  without overwriting the original ledger; a worsened verdict is rolled back automatically and marked `rejected_regression`.
- **Scope-word check**: a claim that omits qualifiers such as 「规模以上 / 重点平台 / 上市公司 / 样本」,
  or whose source scope is narrower than the assertion → `partially_supported`.
- **Chinese numeral normalization**: `百分之三十`, `三成`, `三千五百万` are normalized before comparison.
- **Approximate-quote warning**: with no exact anchor, the nearest number within ±1% is found, judged `partially_supported`, and the difference percentage is recorded.
- git repository initialization + `.github/workflows/ci.yml` (unit tests and benchmarks on Ubuntu/Windows × Py3.10–3.13,
  plus a "two benchmark runs must agree" reproducibility job); `ruff` configuration.

### Fixed
- Numbers in image URLs / date paths (`.../2018/0510/x.jpg`) are no longer used as approximate-match evidence,
  which used to produce false "wrong source" accusations.
- `canonical_number` returns None for digit strings longer than 15 characters (file names/IDs degraded into float exponents and caused false matches).
- Unit checks between Chinese-numeral quotes (`百分之三十`) and claims (`30%`) no longer misjudge.

### Changed
- Single source for the version number: `scripts/cli.py` reads it from `pyproject.toml`, and test assertions match `SKILL.md`.
- Repository cleanup: deleted regenerable generated `hosts/` copies (now `.gitignore`d + generated by one command),
  the unused `library/` scaffold, the outdated `MIGRATION.md`, old demo runs, `config/local.json`,
  and all `__pycache__`.

### Tests
- 155 → **194**, all passing (new `test_ingest.py`, `test_repair_rewrite.py`, `test_llm_audit.py`).

## v0.2.1 (2026-11-24) — Turning "how accurate is it" into a measurable number

### Added
- **Public offline benchmark `bench/`**: `bench/cases.json` (9 core cases + 5 "known capability boundary" cases),
  `scripts/bench.py`, `bench/RESULTS.md`, `vr bench`.
  Current measurement: injected-error detection 11/11, control false alarms 0/16; known boundaries 2/5 meet expectations (stated openly, not deleted).
  Exit codes/thresholds can serve as a CI gate.
- **hash root anchoring**: at fetch time `snapshot_hashes` + `sources_sha256` are written into `manifest.json`;
  verify compares the manifest against `sources.jsonl` and judges `ledger-mismatch` → `not_found` on mismatch.
  This way "edit the snapshot + edit the ledger hash" is caught too.
- `verification.json` gains `manifest_anchors` and `duplicate_sources`.
- `self-check/*-check.json`: `report` / `audit` now run deterministic self-checks on their artifacts (`checks.py` is finally wired up).

### Fixed
- Duplicate-content sources no longer pose as independent corroboration: `duplicate_of` + notes + evidence level dropped to V1.
- `parse_date` no longer drops the month (`2025年7月`, `20250718`, `2025/07`, `2025.07` parse correctly).
- `llm_verify._excerpt` now locates whitespace-insensitively, consistent with the deterministic matching policy (so valid claims are not killed by the LLM).
- `llm_verify` warns when `claims.jsonl` is newer than `claims.verified.jsonl`, suggesting `vr verify` first.
- The minimum quote context threshold is now "at least 4 CJK characters", fixing the rejection of short sentences such as `2024年营收10亿元`.

### Changed
- `audit`'s `passed` counts only `supported` / `inference`; `partially_supported` is counted separately as "insufficient evidence".
- Numbers with the same period and unit but different metrics are now listed grouped by "unit + period" (not posing as conflicts), truncated to 6 entries.
- Metrics and boundaries in `SKILL.md` / `PROJECT.md` / `docs/STRATEGY.md` / `docs/AUDIT-2026-11.md` updated in sync.

### Tests
- 142 → **155**, all passing (new `test_bench.py`, `test_anchors.py`).

## v0.2.0 (2026-11-24) — Shifting from "generate verifiable reports" to "verify existing reports"

Positioning shift: the main entry point moves from `run` (generate) to `audit` (verify). The rationale is in `docs/STRATEGY.md`,
and problem evidence with the fix mapping is in `docs/AUDIT-2026-11.md`.

### Added
- `scripts/audit.py`: report → automatic parsing/sentence splitting/reference resolution → snapshot fetch → numeric anchor localization →
  **cutting quotes verbatim from the snapshot** → claim ledger → evidence pack. Produces `outputs/audit.md/json`.
- `scripts/conflicts.py`: cross-source numeric conflict detection (same unit + same period + same metric + different sources),
  plus low-confidence groups of "same period, different metric".
- Wrong-source detection: the number is not in the cited snapshot but is in another source → suggests "should change to sX".
- Uncited detection: numbers with no citation → searched automatically across all sources, with "suggest adding a citation".
- `scripts/cli.py` + `pyproject.toml`: the `vr` / `veriresearch` commands, including `doctor`.
- `recipes/report-verification.md` rewritten as a verification recipe; `examples/market-research/` gains
  a report with planted errors and the expected output.
- `docs/STRATEGY.md` (positioning decision doc), `docs/AUDIT-2026-11.md` (technical audit and fix mapping),
  `research/competitor-scan-2026-11.md` (first-hand research on peer projects).

### Changed
- Verification hardening: direction/negation consistency (opposite → `contradicted`), text overlap, too-short quote protection,
  missing hash/source binding capped at V1, unknown `status` no longer treated as 200.
- New `unsafe` definition (not_found + contradicted + partially_supported + stale + ambiguous);
  `verify` / `report` / `audit` exit non-zero when issues are found (usable as a pre-release gate).
- citation coverage counts only the narrative body (generated tables excluded) and no longer self-certifies 100%.
- `report.md` splits out an "insufficient evidence (must not be used as fact)" section; `partially_supported` is no longer mixed into verified facts.
- Fetching: real status or `status_source=unknown`; error pages detected and rejected; `fetch.use_proxy` (direct connection by default);
  content-type routing, `fetch.max_bytes` truncation; scrapling timeouts; `sources.jsonl` appends instead of overwriting,
  same-URL reuse, stable `source_id`.
- Search: `discover` gains a relevance threshold and errors out instead of pretending to succeed when results are irrelevant.
- Portability: removed the hard-coded `D:\VeriResearch\runs`; six-stage output-root resolution; `find_run` supports
  `--root`/env/config/last_root; retries when creating runs concurrently; atomic config writes, no crash on read-only directories, EOF fallback.
- `SKILL.md` / `PROJECT.md` / `README.md` rewritten for the new positioning.
- hosts regenerated (0.2.0, including audit/conflicts/docs), usable when copied elsewhere (measured: output_root lands in `~/VeriResearch/runs`).

### Fixed
- `_read_urls` crashed by parsing JSONL as JSON; a missing file produced a raw traceback.
- `--agent-command` had no effect under the default `mode=local`.
- `verification.llm.enabled=false` was ineffective; `llm_verify` gave no next step when no model was configured.
- Windows BOM caused `read_json`/claims/report reads to fail.
- `schemas/claim.schema.json` was missing new fields (which `additionalProperties: false` then judged illegal).

### Tests
- 57 → **142**, all passing. New `test_audit.py` / `test_conflicts.py` /
  `test_verify_hardening.py` / `test_fetch_fixes.py` / `test_portability.py`.

### Known limits (not fixed; see `docs/AUDIT-2026-11.md` §9; v0.2.1 fixed most of them)
- The semantic layer (exaggeration, scope, relevance, argument quality) still needs an independent LLM or a human.
- `inference` can be abused (reports must label it explicitly).
- `published_at` depends on the fetch path (`scrapling:get` produces md only).
- Chinese ellipsis-joined quotes, Chinese numeral conversion, and rounded citations produce false negatives.
- No git/CI (`bench.py` can already serve as a gate).

## v0.1.2 — Evidence-chain hardening
Snapshot path containment, hash recomputation, numeric token boundaries, claim number/unit validation, `published_at`,
`claim_id` validation, `ambiguous`, coverage recomputation, SSRF protection, `quote_match`, source independence,
`--workers` concurrent verification, `repair.py`.

## v0.1 — MVP
CLI + claim schema + parallel fetching (per-domain rate limiting/retries/dedup/optional agent fallback) + task-level fan-out +
snapshots + deterministic verification + independent LLM verification + a prompt for the storage location + report skeleton + host packages.
