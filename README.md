# VeriResearch / Verifiable Research

> Not "one more report with citations", but a harder question: **which sentences in this report don't hold up?**
> Every fact either points to a **verbatim passage** inside a **runtime snapshot**, or is explicitly marked "no supporting evidence found".

VeriResearch is a local-first **report auditor**: give it an already-written report (AI-written or human-written) plus its links, and it outputs per-claim evidence, a problem list, scope conflicts, and an evidence pack that can be re-verified offline. It does not try to be a general-purpose multi-agent orchestration platform, and generating research reports is **not** its main business.

- Positioning decision: [`docs/STRATEGY.md`](docs/STRATEGY.md)
- Technical audit (which promises used to be false, and what has been fixed): [`docs/AUDIT-2026-11.md`](docs/AUDIT-2026-11.md)
- First-hand comparison with peer projects: [`research/competitor-scan-2026-11.md`](research/competitor-scan-2026-11.md)

## What problem it solves

In AI-written reports, the most common problem is not "bad writing"; it is:

1. **numbers with no citation**;
2. **mis-attributed citations** — the number lives in source A but the report points at B;
3. **the number is not in the cited source at all** (fabricated or carried over from another row);
4. **the direction is reversed** — the source says it fell, the report says it grew;
5. **conflicting scopes** — one metric, three sources, three numbers, and the report quietly picks one.

Eyeballing 30 links cannot catch these. VeriResearch automates them and leaves the evidence behind.

A real audit (`examples/market-research/bad-report.md`, 3 real sources, 8 assertions, completed in under 5 seconds).
The sample output below is in Chinese because the input report is in Chinese:

```
事实性断句：8 条        报告自带引用：88%
通过核查：5/8           未通过：3（2 not_found + 1 contradicted）
─────────────────────────────────────────────────────────────
c3  2024 年营收规模为 512.8 亿元 [3]        not_found
    → 所引来源中找不到该数字（疑似编造或串号）
c4  截至 2024 年底，用户规模达 6.38 亿人     supported
    → 报告没有引用，但已在来源 s1 中找到支撑（建议补引用）
c5  IP 改编量 83250 部（种）[3]              not_found
    → 引用张冠李戴：报告标 s3，数字实际在 s1
c7  营业收入同比下降 29.37% [1]              contradicted
    → 与来源说法相反（来源写的是增长 29.37%）
跨来源口径冲突（1 组）
    → 网络文学营收（2024，差异 11.2%）：495.5（s1）；440（s2）
    → 结论不是「谁对谁错」，而是报告必须并列说明口径
```

Full output: [`examples/market-research/audit-example.md`](examples/market-research/audit-example.md).

## Who it is for / who it is not for

**Suitable for** (details in [`docs/STRATEGY.md`](docs/STRATEGY.md)):

- Industry research / consulting analysts: AI produces the first draft, and before delivery they must be able to answer "where did this number come from".
- Investment / due-diligence researchers: they cross-compare several research reports and must explain scope differences clearly.
- Content editors / operations: a pre-publish gate where a non-zero `vr audit` exit blocks the release.
- Compliance / risk review: they need an evidence pack that can be re-verified offline, not another link.
- AI research product developers: they need a local baseline for "do the citations hold up".

**Not suitable for**:

- People who want one-click research report generation → use Kimi / GPT Researcher / OpenAI Deep Research, which are far stronger at generation.
- People looking for academic literature → use Elicit / Consensus.
- People looking for a general-purpose agent orchestration platform or leaderboard → that is someone else's battlefield.

## Quick start

```bash
# 0. 安装（核心零依赖；Python ≥ 3.10）
pip install -e .          # 装出 vr 命令
# 或：pip install -e ".[doc]"  # 额外支持 CJK/扫描版 PDF（pypdf）
# 或者不安装，直接用脚本：
python scripts/run.py audit --report report.md

# 1. 核查一份报告（它会自动抓取报告里的链接）
vr audit --report report.md

# 2. 看结果
cat runs/<run-id>/outputs/audit.md
```

Supported inputs: `.md` / `.txt` / `.html` / `.docx` / `.pdf` (docx is parsed with the standard library; when a PDF parser is missing,
or the PDF uses CJK/CID encodings or is a scan, it fails with a clear error and a suggestion instead of reading out a pile of garbled text).

Reusing already-fetched snapshots offline:

```bash
vr audit --report report.md --run runs/<id> --no-fetch
```

When the report has no links, supply a source list first:

```bash
vr audit --report report.md --urls urls.txt
```

Each line of `urls.txt` is `title<TAB>URL` or just the URL.

### Semantic review (V3): use "the model you are already running", no API key needed

Deterministic checks only judge "literal text, values, direction, scope words, provenance". Problems such as **rounding, scope phrasing,
exaggeration, or a reversed comparison** can only be judged by a model. The default is `--llm auto`: if an external verifier is configured it is
used, otherwise a **host review pack is generated automatically** (it neither pretends to have run nor silently skips).

**Host mode (recommended, zero keys)**: let the host agent / a subagent act as the verifier; it uses the model of your current session.

```bash
# 1) 生成确定性结论 + 复核包
vr audit --report report.md --llm host
#    -> runs/<id>/llm-verification/host/pack.md
#       runs/<id>/llm-verification/host/verdicts.jsonl   （空模板，逐行写 JSON）

# 2) 宿主 agent（或它开的子代理）读 pack.md，按契约写 verdicts.jsonl
#    长报告可以拆给多个子代理（例如每个 10 条），各自产出一个 verdicts 文件

# 3) 回填并重渲染
vr verify-host --run <id> --verdicts runs/<id>/llm-verification/host/verdicts.jsonl
# 或：vr audit --report report.md --run <id> --no-fetch --llm host --verdicts <file>
```

- By default the review pack lists **every fact claim** (the deterministic layer cannot know which supported claim is actually wrong,
  e.g. a reversed "A is higher than B"); `--only-unsafe` narrows it to uncertain items only, saving tokens at the cost of misses.
- `claim_id` must match; a verdict only takes effect if it is **stricter** than the deterministic one, and a more lenient one is ignored with the reason recorded.
- **Every verdict must carry `claim_sha256`** (on the fingerprint line of the matching claim in `pack.md`, also present in `jobs.json`):
  it binds the verdict to "this version of the claim text + quote + source". A missing fingerprint, a mismatched fingerprint, or a claim
  that is not in the pack (cross-run / old pack / a claim outside `--only-unsafe`) is rejected.
- **A bad line rejects the whole file**: if `verdicts.jsonl` contains a single bad JSON line, an illegal verdict, an unknown `claim_id`, or a
  duplicate `claim_id`, the entire file is not applied (non-zero exit code, no ledger is changed); to apply partially anyway, add
  `--allow-partial` (`merge_host_verdicts(..., allow_partial=True)`).
- A missing claim keeps its deterministic conclusion and is marked `llm_verdict=skipped` (the original `checked_by` is not overwritten).
- **Backfilling from several subagents accumulates**: A's verdicts are merged first and are kept when B's are merged later
  (`claims.llm-verified.jsonl` is the baseline); they do not overwrite each other.
- Subagents are context-isolated from the writer, satisfying writer ≠ judge.
- If the snapshot hash/anchor is invalid at backfill time → that claim is not granted V3, its evidence level drops to V1, and `re-run verify` is suggested.

**External mode (with a key/CLI)**:

```bash
vr audit --report report.md --llm command --llm-command 'your-cli'   # prompt 走 stdin
vr audit --report report.md --llm openai                             # 需 OPENAI_API_KEY
```

Measured: with a reversed comparison ("B is higher than A" in the report vs "A is higher than B" in the source) the deterministic pass judges
supported, while **the host V3 review judges contradicted**; evidence is in `runs/20261124-224318-host-v3-demo/` and
[`bench/RESULTS-semantic.md`](bench/RESULTS-semantic.md).

### Repair loop

```bash
python scripts/repair.py --run <id> --json            # 每条问题 claim 的改写候选
python scripts/repair.py --run <id> --apply safest    # 应用安全候选并自动重跑核查
```

`--apply` only writes `claims/claims.repaired.jsonl`; it **does not overwrite** your original ledger and does not rewrite the report
body. If a claim's verdict gets worse after applying, that claim is rolled back automatically.

### Real-report benchmark (dev split)

```bash
vr bench-real --cases-dir bench/real/cases --labels gold          # 表格
vr bench-real --cases-dir bench/real/cases --labels gold --json   # 机器可读
```

- 6 reports written the way real reports are written × 35 double-annotated items (κ=0.797), citing real web snapshots, runnable offline.
- First run: `unsafe_recall 0.778 (7/9)`, `false_alarm 0.154 (4/26)`, conflicts 6/6, numeric-class detection 3/3;
  period class 1/3, false alarms on non-numeric statements 2/6 — **this is the dev split and must not be read as a public accuracy rate**.
- Spec/limits/known gaps: [`bench/real/spec.md`](bench/real/spec.md) | results and reproduction: [`bench/real/RESULTS.md`](bench/real/RESULTS.md).

### Release gate (`vr gate`, CI/host)

```bash
vr gate --run <run> --profile research                       # 绝对阈值
vr gate --run <run> --baseline .github/audit-baseline.json   # 增量：只拦新增/变差
vr gate --run <run> --mode host                              # 宿主用：一行 JSON
```

- Exit codes: 0 publishable / 1 blocked / 2 cannot evaluate (missing data is never silently let through).
- profile: `research` (unverified ≤30%), `due-diligence` (≤15%), `compliance` (=0; conflicts / uncited / V1 all block).
- The **incremental baseline** is the key to getting this into CI: legacy issues only warn, and a PR turns red only for "new problems / regressions".
- Templates: [`docs/CI-GATE.md`](docs/CI-GATE.md) · [`examples/ci/audit-gate.yml`](examples/ci/audit-gate.yml)
  · [`.github/actions/audit-gate/action.yml`](.github/actions/audit-gate/action.yml) · [`.pre-commit-hooks.yaml`](.pre-commit-hooks.yaml).

### Evidence pack: export / offline verification / external anchor

```bash
vr evidence root   --run <id>                     # 证据根 pack_root
vr evidence export --run <id> --out pack.zip      # 确定性 zip（同一 run 两次导出字节一致）
vr evidence verify pack.zip                       # 离线验包：0=通过 1=不一致 2=无法验证
vr evidence verify pack.zip --expect-root sha256:…   # 用包外锚校验
vr evidence anchor pack.zip                       # 打印一行可粘贴的锚（写进 git commit/工单/邮件）
```

- Verification chain: actual snapshot hash vs ledger `content_hash` → `sources_sha256` vs manifest → manifest anchor vs ledger →
  pack root hash → per-file sha256 from `PACK.json` inside the zip. Any mismatch gives rc=1.
- **External anchor**: record `pack_root` (or `zip_sha256`) **outside the pack**, and a whole-pack forgery that self-consistently rewrites
  "snapshot + ledger + manifest" together becomes detectable — measured: verifying only the pack internals gives rc=0, while `--expect-root` gives rc=1 (anchor-mismatch).
- Spec and threat model: [`docs/evidence-pack-v1.md`](docs/evidence-pack-v1.md).

### Auditing reports generated by VeriResearch itself

VeriResearch reports mark cited claims with `[cN]`. To audit one of them, use `--ledger` to map `[cN]` back to sources:

```bash
vr audit --report runs/<id>/outputs/report.md \
  --run runs/<id> --no-fetch \
  --ledger runs/<id>/claims/claims.jsonl
```

> Research-mode runs come with their own `outputs/report.md` and its `claims.verified.jsonl` / `verification.*`.
> Re-running directly with `--run` would overwrite these evidence files, so it is refused by default (exit code 2); copy the run first,
> or add `--in-place` explicitly when you really do want to re-check in place.

### Building an evidence-backed research report from scratch (secondary entry point)

```bash
vr init --slug market-research
vr discover --run runs/<id> --query "中国网络文学 市场 2025"   # 或用 --manual urls.txt
vr fetch --run runs/<id> --urls urls.txt
vr verify --run runs/<id> --claims claims.jsonl
vr report --run runs/<id> --title "市场调研"
```

One command runs the first four steps:

```bash
vr run --slug demo --urls urls.txt --claims claims.jsonl --title "Demo"
```

**Note**: on this path the claim ledger has to be filled by the host agent (or a human) with quotes excerpted **verbatim** from the
snapshots. The main `vr audit` flow does not need this — it cuts quotes from the snapshots itself.

## What it actually checks

| Finding | Check | Deterministic | Notes |
|---|---|---|---|
| Is it cited | `audit.uncited` | ✅ | a sentence containing a number with a unit has no source attached |
| Is the citation mis-attributed | `audit.citation_mismatch` | ✅ | the number is not in the cited snapshot but is in another source → suggests the source to switch to |
| Is the number in the source | `not_found` | ✅ | the quote cannot be localized to a numeric anchor in the snapshot |
| Does the direction agree | `contradicted` | ✅ | growth/decline or a negation is the opposite of the source |
| Do the scopes conflict | `outputs/conflicts.md` | ✅ | same unit + same period + same metric + different values + different sources |
| Statistical scope words | `partially_supported` + note | ✅ | the source is limited to 「规模以上 / 重点平台 / 上市公司」 but the assertion omits it |
| Rounded citations | `partially_supported` + note | ✅ approximate warning | `12.35` written as `about 12.4` → finds the nearest number and flags the difference; not treated as exact support |
| Is the quote verbatim | `quote_match` = `exact`/`fuzzy`/`none` | ✅ | quotes are sliced from the snapshot by the program, so `exact` is a construction result; `fuzzy` (≥0.9 but not a contiguous substring) counts only as insufficient evidence and is **not judged supported** |
| Has the snapshot been modified | `snapshot_hash_verified` | ✅ | sha256 recomputed |
| Does it really support it semantically | `evidence_level` = V3 | ❌ needs an LLM | independent LLM review that cannot see the report or the author's reasoning |

Evidence levels:

- **V1**: the snapshot exists (path containment + hash recomputation) and the quote matches;
- **V2**: V1 + value/period/unit/number + direction agreement + text overlap;
- **V3**: V2 + an independent LLM judging supported + hash verification passing;
- **V4** (planned): a high-stakes claim needs a second independent source or an explicit conflict record.

## Benchmark: how accurate is it really

Not "we think it is accurate", but **offline-reproducible measurements**:

```bash
python scripts/bench.py          # 或：vr bench
```

| Metric | Measured | Notes |
|---|---|---|
| Injected-error detection rate | **11/11 (100%)** | fabricated numbers / mis-attributed citations / reversed direction / unit-period mismatches / missing citations / scope conflicts |
| False-alarm rate | **1/16 (6.25%)** | of 16 correctly cited controls, 15 are judged supported; 1 cross-lingual item is downgraded to partially_supported and counts as a false alarm by definition |
| Known capability boundaries | 4/6 meet expectations | the remaining 2 (rounding, comparison direction) are backstopped by V3 semantic review, see [`bench/RESULTS-semantic.md`](bench/RESULTS-semantic.md) |

**To be clear**: the core cases were written by the project author, there are only 9 of them, and they can only show that "the implementation has not obviously
regressed"; they **do not represent the detection rate on external real reports**. Known-boundary cases (`informational`) are deliberately kept in the benchmark so they are
counted, rather than removed from the denominator. Full results: [`bench/RESULTS.md`](bench/RESULTS.md),
boundary list: [`docs/AUDIT-2026-11.md`](docs/AUDIT-2026-11.md) sections 9–10.

## Output layout

```
runs/<timestamp>-<slug>/
  manifest.json              # 状态、计数、实际输出根目录
  sources.jsonl              # source_id/url/final_url/status/hash/published_at
  snapshots/                 # 运行时快照：s1.md / s1.html …
  claims/
    claims.jsonl             # 原始 ledger
    claims.verified.jsonl    # 确定性核查后
    claims.llm-verified.jsonl# 独立 LLM 复核后（可选）
  outputs/
    audit.md                 # ★ 人读：风险排序的问题清单 + 建议动作
    audit.json               # ★ 机读结论
    conflicts.md / .json     # 跨来源口径冲突
    verification.md / .json  # 确定性核查明细
    report.md                # 报告骨架 + 证据表（研究模式）
  logs/ self-check/ sources/
```

Exit codes (usable for CI / a pre-publish gate; identical across `vr audit`, `python scripts/audit.py` and `python scripts/run.py audit`):
`0` no unsafe findings; `1` problems found (uncited / mis-attributed / fabricated / reversed direction / cross-source conflict / insufficient
evidence `partially_supported` / some sources missing); `2` unable to audit (report missing, no sources, no usable snapshot, bad arguments).

## Host form: skill + CLI

VeriResearch is **skill-first**:

- the root `SKILL.md` is the source of truth, defining the audit workflow and the hard rules;
- `python scripts/build_hosts.py` generates two host packages:
  - `hosts/claude-code/`: the Claude Code plugin (`.claude-plugin/plugin.json` + the `/veriresearch` command + the skill);
  - `hosts/cherry/skills/veriresearch/`: the Cherry skill directory.
- it is **not an MCP server** and is tied to no specific model; the LLM review can be any CLI or any OpenAI-compatible API.

Installing into Cherry Studio:

```powershell
python scripts/build_hosts.py
Copy-Item -Recurse -Force D:\VeriResearch\hosts\cherry\skills\veriresearch `
  "$env:APPDATA\CherryStudio\Data\Skills\veriresearch"
```

Installing into Claude Code:

```powershell
Copy-Item -Recurse -Force D:\VeriResearch\hosts\claude-code\skills\veriresearch `
  "$HOME\.claude\skills\veriresearch"
```

Once installed, say "use VeriResearch to audit this report" in the conversation, or use `/veriresearch`.

## Storage location

By default it writes to `<project dir>/runs` (the repository itself) or `~/VeriResearch/runs` (when copied elsewhere).
Resolution order: `--root` → `VERIRESEARCH_OUTPUT_ROOT` → `output_root` in `config/local.json`
→ `runs/` inside the repository → `~/VeriResearch/runs`. Non-interactive environments print the final directory instead of silently writing somewhere.

## Large-scale fetching / many tasks

- Fetching is deterministic: `vr fetch` runs locally in parallel with multiple workers, rate-limits per domain, retries, and deduplicates by content hash, with **0 agent turns**.
- When you need to "search within a site, judge, and extract structured facts", use `scripts/fanout.py`: one agent per task, output to `outputs/<task-id>.md`.
- Do not use an agent for plain page fetching.

## Safety and known boundaries

- **Snapshots are trusted only as verified**: verify accepts only paths under `runs/<id>/snapshots/` and recomputes sha256;
  path traversal or a hash mismatch → `not_found`.
- **hash root anchoring**: at fetch time every snapshot's hash is written into `manifest.json` (plus `sources_sha256`).
  `sources.jsonl` and `snapshots/` live in the same writable directory, so a ledger proving itself is useless; if the two do not line up →
  `ledger-mismatch` (`not_found`), and the evidence level is capped at V1.
- **Duplicate content does not pose as independent corroboration**: when the same bytes are served by two URLs, the latter's claims are marked `duplicate_of`,
  the evidence level drops to V1, and the notes say "not independent corroboration".
- **Status honesty**: when the real HTTP status code cannot be obtained it records `status: unknown` instead of pretending it is 200;
  obvious error pages (404/403/verification pages) are detected and kept out of the evidence chain.
- **Numbers/periods/units**: `value=5` does not match `1500`; numbers in the claim must appear in the quote;
  `亿元/亿` and `万人/万` are treated as the same unit.
- **Direction/negation**: the claim's direction words are the opposite of the quote's (growth vs decline, a negation) → `contradicted`.
- **Statistical scope**: the source is limited to 「规模以上 / 重点平台 / 上市公司 / 样本」 but the assertion omits it → `partially_supported`.
- **Chinese numerals**: `百分之三十`, `三成`, `三千五百万` are normalized into numbers before comparison.
- **Approximate quotes**: when no exact number is found, the nearest number within ±1% only gets an "approximate" downgrade; it is never treated as exact support.
- **Freshness**: freshness is checked when `published_at` can be extracted from HTML meta/JSON-LD;
  when it cannot, it is marked `freshness unchecked` instead of pretending it was verified.
- **Self-check**: `report` / `audit` artifacts write `self-check/*-check.json` (existence, encoding, length, headings).
- **SSRF**: http(s) private/loopback/link-local addresses are rejected by default;
  intranet research requires explicitly setting `fetch.allow_private_networks=true`.
- **Source independence**: counts unique domains/publishers, duplicate-content groups, and how often each source is cited.
- **Still not done**: retraction/DOI checks, URL reachability re-checks, mandatory second sources, and a benchmark expanded with external reports (in progress).
- **LLM review is a suggestion, not a guarantee**: it only reads the claim + quote + snapshot; `ambiguous` is left to a human.

## Engineering and CI

- The core has zero third-party dependencies (standard library only); `scrapling` (the fetch backend) and `pypdf` (PDF) are both optional.
- Unit tests: `python -m unittest discover -s tests` (694 tests, no network).
- Benchmark gate: `python scripts/bench.py` (non-zero exit when recall / false alarm falls below the threshold).
- CI: `.github/workflows/ci.yml` runs the tests and the benchmark on Ubuntu + Windows × Python 3.10–3.13,
  and verifies benchmark reproducibility (two runs must produce identical results).
- Lint (optional): `pip install ruff && ruff check scripts tests` (configuration in `pyproject.toml`).
- A git repository is initialized; `runs/` and `config/local.json` are not version-controlled.

## Design principles

1. **Audit-first**: first prove "where this report does not hold up", then talk about generation.
2. **No snapshot, no evidence**: a URL without a runtime snapshot is not evidence.
3. **Quotes are cut by the program**: a quote is a substring of the snapshot, which eliminates hand-copied quotes and "quote beautification".
4. **Deterministic first**: numbers/units/periods/direction/hashes/conflicts are judged in code first; the model only does semantic judgment.
5. **Writer ≠ judge**: the verifier cannot be the writer and cannot read the report or the author's reasoning.
6. **Local-first**: snapshots, claims, and run records all stay local; a cloud model only receives the necessary excerpts.
7. **Thin skill, thick data**: `SKILL.md` stays small; knowledge lives in `docs/`, `recipes/`, `library/`.
8. **No general orchestration**: a fixed pipeline; multiple agents are used only for parallel source collection and independent verification.

## Directory layout

| Path | Purpose |
|---|---|
| `SKILL.md` | the host agent's entry skill (audit workflow + hard rules) |
| `PROJECT.md` | product definition, target users, metrics, roadmap |
| `docs/STRATEGY.md` | positioning decision doc (why we are not a generator) |
| `docs/AUDIT-2026-11.md` | technical audit: problem list and fix mapping |
| `scripts/audit.py` | ★ report audit: report → claim ledger → evidence pack |
| `scripts/ingest.py` | input parsing: md/txt/html/docx/pdf (stdlib first, optional pypdf) |
| `scripts/conflicts.py` | cross-source numeric conflict detection |
| `scripts/run.py` | CLI: init/discover/fetch/verify/report/status/audit/run |
| `scripts/verify.py` | deterministic verification (snapshot/quote/number/direction/scope/hash) |
| `scripts/fetch.py` | local fetching and snapshots (status honesty, error-page detection, deduplication) |
| `scripts/llm_verify.py` | independent LLM review (V3, parallel via `--workers`) |
| `scripts/repair.py` | rewrite candidates + apply + automatic re-run (does not overwrite the original ledger) |
| `scripts/cli.py` | the unified `vr` / `veriresearch` entry point (including `doctor`) |
| `scripts/bench.py` | offline benchmark: injected-error detection rate and false-alarm rate |
| `bench/` | benchmark cases (`cases.json`) and results (`RESULTS.md`) |
| `.github/workflows/ci.yml` | CI: tests + benchmark + benchmark reproducibility |
| `schemas/` | JSON Schema for claim/source/run |
| `recipes/` | task recipes: `report-verification.md` (primary), `market-research.md` |
| `tests/` | unit tests that do not depend on external models |
| `research/` | first-hand research archive on competitors and academic tools |

## Compared with peer projects

| | GPT Researcher / STORM / OpenAI DR | FActScore / ALCE / RefChecker | VeriResearch |
|---|---|---|---|
| Main output | A report with citations | A score | **A per-claim evidence pack** |
| Claim-level verification | Not claimed | Yes (for evaluation) | **Yes (for production use)** |
| Source snapshot retention | No | No | **Yes (sha256)** |
| Offline re-verification | No | No | **Yes** |
| Number/scope/freshness checks | No | No | **Yes** |
| Report generation | Strong | — | Weak (not competing) |

Conclusion: we do not compete on generation; we fill the gap on evidence. See `docs/STRATEGY.md`.

## Project status

- **v0.3.2** — usable audit engine, not a claim of general accuracy.
- Unit tests: **696** (CI matrix: ubuntu/windows × Python 3.10–3.13, all green).
- Real-report benchmark (**dev split only**): 6 reports, 35 double-annotated claims
  (Cohen's κ 0.797); `unsafe_recall 9/9`, `false_alarm 2/26`, exact 31/35.
- Offline benchmark (injected errors): recall 11/11, false alarm 1/16.

## Known limitations

Read these before relying on the output; they are measured, not hypothetical.

1. **Cross-language qualitative statements**: a Chinese claim supported by an
   English sentence is located through a curated glossary and capped at
   `partially_supported` unless the polarity clearly contradicts it. Both
   remaining false alarms in the dev split are this case.
2. **Small benchmark**: 6 reports over 2 domains (Chinese industry, Python docs).
   Numbers above are a **dev split**, not an external leaderboard; English
   reports, finance, policy, PDF/DOCX inputs are largely untested.
3. **Trust boundary**: a self-consistent rewrite of snapshots + ledger + manifest
   cannot be detected locally; use `vr evidence export` and record `pack_root`
   outside the pack (see `docs/evidence-pack-v1.md`).
4. **V3 (independent LLM review)** requires a host agent / command / OpenAI key;
   the shipped tests exercise the plumbing but no real model is bundled.
5. **`stale` freshness checks** have no real-sample coverage yet.
6. Not a replacement for a human sign-off: it narrows where to look.

## License

MIT, see `LICENSE`.
