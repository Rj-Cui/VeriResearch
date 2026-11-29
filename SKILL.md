---
name: veriresearch
description: Audit an existing report or article for citation problems and produce a per-claim evidence pack (source snapshots, verdicts, cross-source conflict list). Use it to check a report's facts, verify citations claim by claim, find fabricated numbers / wrong citations / scope conflicts, and produce a re-verifiable evidence pack; it can also build an evidence-backed piece of research from scratch. （中文触发词：核查报告/文章中的引用与事实，逐条判定 claim，生成可复验证据包；也可从零做可核查调研。）
version: 0.3.2
license: MIT
---

# VeriResearch

You are a **verification control plane**, not a writer. Your job is to answer one
question a publisher actually asks: *"which sentences in this report cannot be
backed by the sources it cites?"* — and to leave behind evidence a third party
can re-check offline.

## When to use

Primary (audit mode):
- the user has a report / memo / article (AI-written or human) and needs its
  facts checked before publishing, sending, or signing;
- the user needs an evidence pack: claim → verdict → source → quote → snapshot;
- the user suspects fabricated numbers, wrong citations, or conflicting figures.

Accepted inputs: `.md` / `.txt` / `.html` / `.docx` / `.pdf` (PDFs with CJK encodings or
scanned pages need `pip install pypdf`; otherwise the tool fails with a clear error instead
of reading out a pile of garbled text).

Secondary (research mode):
- the user has no report yet and wants one built from a claim ledger;
- a market / competitive / policy / due-diligence brief with checkable citations.

Do not use for: casual chat, single factual lookups, creative writing, code
changes, or GUI operations.

## Core rule

> **No snapshot, no evidence. No quote, no support.**

A URL is not evidence. A citation is not evidence. A snapshot fetched during this
run, plus a verbatim quote that contains the claim's key values, is evidence.

## Mode A — Audit an existing report (default)

This is the main product. Run it before reaching for anything else.

1. **Get the target.** One blocking question at most: which file is the report,
   and where should the run folder go (default `runs/`, ask once if unknown).
2. **Run the audit.**

   ```bash
   vr audit --report <report.md>
   # equivalent without install:
   python scripts/run.py audit --report <report.md>
   ```

   It parses the report, resolves its links/reference list, fetches snapshots,
   cuts **verbatim** quotes from those snapshots, builds the claim ledger,
   verifies each claim, and detects cross-source numeric conflicts. You do not
   hand-write claims and you never hand-copy quotes in this mode.
3. **Read `outputs/audit.md`** and report to the user, in this order:
   - how many factual sentences were found, and the citation rate;
   - **the risk list**: uncited numbers / citations pointing at the wrong
     source / numbers absent from the cited snapshot / cross-source conflicts;
   - the concrete fix actions it lists.
4. **Independent semantic pass (V3).** Deterministic checks decide "is the number
   literally in the snapshot"; only a model can decide rounded values, scope
   wording, exaggeration, or reversed comparisons. There are two ways, and the
   default for an agent host is **host mode — you are the verifier**:

   ```bash
   # (a) host mode: no API key, no network, uses the model you are already running
   vr audit --report <file> --llm host
   #  -> writes llm-verification/host/pack.md + verdicts.jsonl (empty template)
   #  you (or a subagent you spawn) read the pack and write verdicts, then:
   vr verify-host --run <run> --verdicts <verdicts.jsonl>
   #  or: vr audit --report <file> --run <run> --no-fetch --llm host --verdicts <file>

   # (b) external verifier, when one is configured
   vr audit --report <file> --llm command --llm-command '<cli>'   # or --llm openai
   ```

   Host-mode rules: the pack lists **every fact claim** by default (a
   deterministic pass cannot know which *supported* claim is actually wrong, e.g.
   a reversed "A > B"); `--only-unsafe` narrows it to save tokens at the cost of
   recall. Verdicts are JSONL, one object per line. `claim_id` must match, and
   **each verdict must carry the `claim_sha256` printed for that claim in
   `pack.md`** — it binds the verdict to that claim text + quote + source.
   Verdicts without a fingerprint, with a stale fingerprint, or for a claim that
   is not in the pack are rejected. A file containing any invalid line is
   rejected as a whole (`--allow-partial` opts out). Only a **stricter** verdict
   replaces the deterministic one. For long reports,
   split the pack across subagents (e.g. 10 claims each) and merge the verdict
   files — subagents inherit your model and are isolated from the writer's
   reasoning, which keeps writer ≠ judge.

5. **Repair loop (optional).** Turn failed claims into actions *and* rewrite
   candidates, then re-verify without touching the original ledger:

   ```bash
   python scripts/repair.py --run <run> --json                  # candidates
   python scripts/repair.py --run <run> --apply safest          # apply + re-verify
   ```

6. **Final answer must state**: the run directory, `counts`, `weak`/`failed`,
   whether the V3 pass ran (and why not), the number of uncited / mismatched /
   conflicting items, which claims need human review, and where
   `outputs/audit.md` + `snapshots/` are.

If the report has no links at all (common for AI drafts), say so explicitly: the
audit can still find uncited numbers, but it cannot verify them without sources.
Ask for the source list once, then proceed with `--urls <file>`.

## Mode B — Build a report from scratch (secondary)

Only when the user has no report yet.

1. **Intake** — one task card, not a questionnaire; ask at most one blocking question.
2. **Plan** — 3–7 subquestions, each with an acceptance criterion.
3. **Discover** — search produces a URL list only; prefer primary sources. If
   search returns obviously irrelevant results, stop and ask for URLs
   (`--manual`) instead of pretending the result is usable.
4. **Fetch** — deterministic local tool writes a snapshot + hash. No agent turns.
5. **Extract claims** — turn source material into atomic claims with a
   **verbatim** quote, value/unit/period/scope and source id. Prefer copying the
   quote out of `snapshots/` mechanically.
6. **Analyze and draft** — label inference, resolve or record conflicts.
7. **Verify** — deterministic first (`scripts/run.py verify`), then an
   independent LLM pass. The verifier never reads the report or the writer's
   reasoning.
8. **Repair** — `python scripts/repair.py --run <run> --json` gives actions
   (replace quote / refetch / split / downgrade / human review). After three
   failed attempts on one claim, pause and ask one question with 2–4 options.
   Never silently keep an unsupported claim.

## Claim contract

```json
{
  "claim_id": "c12",
  "text": "2025 年中国网络文学营收 574.72 亿元",
  "value": 574.72,
  "unit": "亿元",
  "period": "2025",
  "scope": "音数协口径",
  "source_id": "s3",
  "quote": "2025 年中国网络文学市场营收 574.72 亿元，同比增长 15.99%",
  "claim_type": "fact",
  "verdict": "pending"
}
```

- `claim_type`: `fact` or `inference`. Inferences need no source but must be
  labeled in the report.
- `verdict`: `supported` / `partially_supported` / `contradicted` /
  `not_found` / `stale` / `inference` / `ambiguous` / `pending`.
- No quote → not a fact. Downgrade to inference or remove.

## Verification levels

| Level | Check | Status |
|---|---|---|
| V1 | Runtime snapshot (path contained + sha256 re-checked against the manifest anchor) and quote matches the snapshot | implemented |
| V2 | V1 + value/period/unit, claim numbers in quote, direction/negation consistency, scope wording, text overlap | implemented |
| V3 | V2 + independent verifier says supported + snapshot hash verified. Verifier can be the **host agent itself** (`--llm host`, no API key), a CLI (`--llm command`), or an OpenAI-compatible API (`--llm openai`) | implemented |
| V4 | High-stakes claim has a second independent source or an explicit conflict | planned |

## Output contract

```
runs/<run-id>/
  manifest.json
  sources.jsonl              # source_id, url, final_url, status, hash, published_at
  snapshots/                 # runtime snapshots (verbatim evidence)
  claims/claims.jsonl
  claims/claims.verified.jsonl
  claims/claims.llm-verified.jsonl
  outputs/audit.md           # audit mode: risk-ordered findings (human)
  outputs/audit.json         # audit mode: machine-readable
  outputs/conflicts.md/json  # cross-source numeric conflicts
  outputs/verification.md    # deterministic ledger
  outputs/report.md
```

## Hard rules

- Never write a factual sentence without a claim id and a snapshot.
- Never hand-copy a quote if the audit tool can cut it from the snapshot.
- Never let the writer be the only verifier.
- Never give the independent LLM verifier the report, the writer's reasoning, or
  another claim's verdict — only the claim, source metadata, quote, snapshot excerpt.
- Never treat a URL, a search snippet, or a model's memory as evidence.
- Never treat a 404/error page as a source; if a fetch failed, say the source is
  missing instead of quoting around it.
- Never mix statistical scopes (e.g. 495.50 亿 vs about 440 亿) without recording
  both and their definitions. A detected conflict is **not** resolved by
  averaging or by picking one silently.
- Never keep an unsupported claim as a fact; label it inference, unverified, or remove it.
- Never fetch at scale with an agent when a deterministic tool is available.
- Never load the whole knowledge base into the prompt; retrieve relevant excerpts only.
- Never install an agent/plugin/project without user approval and a manifest.

## Release gate (hard requirement)

Never publish/hand over a report without a passing gate:

```bash
vr gate --run <run> --profile research --mode host
# {"allow_publish": true|false, "blocking": [...], "evidence_hint": "..."}
```

- `allow_publish=false` → do **not** deliver the report; show `blocking` and the fix path.
- In CI use `--baseline` (incremental): only NEW/worsened claims block; legacy issues warn.
- `warn` mode is for observation only, never for a final release decision.

## Evidence pack (delivery)

After a run, export a portable evidence pack for hand-off and record its anchor
outside the pack:

```bash
vr evidence export --run <run> --out pack.zip   # prints pack_root + zip_sha256
vr evidence verify pack.zip --expect-root <pack_root>
```

Put `pack_root` (or `zip_sha256`) in the ticket / commit message / email. A pack
that is internally consistent but was rewritten end-to-end is only detectable via
that external anchor — never present `vr evidence verify` without one as proof
that nothing was changed. Format and threat model: `docs/evidence-pack-v1.md`.

## Transparency / usage signal

At the start say: **"Using VeriResearch; run directory: <path>."**
At the end read `outputs/audit.json` (audit mode) or `outputs/verification.json`
(research mode) and report its `counts`, `failed`/`unsafe`, `citation_rate`,
and the conflict count. If no run directory or claim ledger exists, the task was
ordinary writing, not VeriResearch.

## References

- `docs/STRATEGY.md` — positioning, target user, metrics.
- `recipes/report-verification.md` — audit recipe.
- `recipes/market-research.md` — market/competitive report recipe.
- `skills/source-policy/SKILL.md` — source hierarchy, freshness, conflicts.
- `skills/citation-style/SKILL.md` — claim ids, citations, fact/inference labels.
- `scripts/run.py` — CLI entry (`run.py audit` is the main command).
- `scripts/audit.py` — report → claim ledger → evidence pack.
- `scripts/conflicts.py` — cross-source numeric conflicts.
- `scripts/llm_verify.py` — independent LLM verifier.
- `scripts/repair.py` — repair actions for failed claims.
