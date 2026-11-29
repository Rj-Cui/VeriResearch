# VeriResearch positioning decision (2026-11-24)

> This document answers four questions: what problems the project has now, where it is strong and weak versus comparable projects, who exactly the target users should be, and where to go next.
> For technical evidence see [`AUDIT-2026-11.md`](AUDIT-2026-11.md); for first-hand competitor material see [`../research/competitor-scan-2026-11.md`](../research/competitor-scan-2026-11.md).

## 0. Conclusion first

**Stop building "yet another deep research report generator"; shift the product focus to "verifiability audits of reports that are already written".**

- The existing code's asset is the **evidence-chain engine** (source snapshots + per-claim verdicts + a re-verifiable evidence pack), not report generation. The generation part (the discover/fetch/fanout/report skeleton) is a commoditized capability, and that space is already saturated by 30k★ open-source projects and four major vendors' SaaS.
- The biggest product defect of the existing code is also exposed most clearly here: **the step from "a report" to "a verifiable claim ledger" is manual**. The project provides a verifier but no entry point for "turn a report into claims", so ordinary users simply cannot get started.
- This overhaul therefore moves the entry point from `run` (generation) to `audit` (verification), and adds cross-source conflict detection.

**The target users are: Chinese-language knowledge-worker teams that write research reports with AI but must sign off on the content** (industry/consulting analysts, investment and due-diligence researchers, content editors and operations leads, compliance/risk reviewers), with **AI agents** (Claude Code / Cherry Studio / DeepSeek Harness) as the primary entry point and the CLI only as the engine.

---

## 1. What problems the project has now

Three layers, all with reproducible evidence (see `AUDIT-2026-11.md` for details).

### 1.1 Product layer: the most expensive action is left to nobody

| Symptom | Evidence | Consequence |
|---|---|---|
| No command that "turns a report into claims" | The original file list under `scripts/` had only fetch/verify/report, no extract/audit; `SKILL.md:64` describes "extracting claims" as the host agent's job | Users must hand-write JSONL (with verbatim quotes) before they can use the verifier → in practice only the author can use it |
| The output is "a verification table + a shell" | `report.py` renders claim tables; the body text has to be supplied manually via `--narrative` | Completely uncompetitive as a "report generator" |
| No comparison benchmark / no quantitative metrics | The repo had no `bench/`, and the README had only one manual demo | Cannot prove that "verification works", and therefore cannot make external promises |

### 1.2 Evidence-chain layer: promises stronger than the implementation (P0)

- **Only numbers are checked, not semantics**: the checks in `verify.py` covered only value/period/unit + whether the claim's numbers appear in the quote. Measured: claim "公司业绩大幅下滑" ("company performance fell sharply") + quote taken from "同比下降30%" ("down 30% year on year") → judged `supported / V2 / high`; claim "净利润500亿元" ("net profit of RMB 50 billion") + quote "营收500亿元" ("revenue of RMB 50 billion") → also `supported`.
- **The hash can be bypassed**: delete `content_hash` or write all zeros → `hash_verified=False` but V2 is still assigned; "snapshots are trustworthy" does not hold.
- **404 is recorded as 200**: the default Scrapling path could not obtain the real status code and fell back to `status = status or 200`, so error pages could enter the evidence chain.
- **The freshness check never fires**: the default fetch path does not extract `published_at` (all three real sources in the demo were empty), making `stale` unreachable.
- Conclusion: **the README statements "404/5xx counts as failure", "url/fetched_at/status participate in the verdict", and "a hash mismatch counts as failure" were false at the time**. For a product that sells "trustworthiness", this is the most damaging class of problem: not weak capability, but claims that do not match the implementation.

### 1.3 Engineering layer: it cannot even run once installed

- `config.py` hard-codes `D:/VeriResearch/runs`; `workspace.find_run` only recognizes `PROJECT_ROOT/runs`. After the skill directory is copied into Cherry/Claude skills, looking up a run by run-id **always fails**, and output is written back to the author's machine path.
- There is no `pyproject.toml` / console entry, so you must `cd` to the repo root and run `python scripts/run.py`; `runs/` is excluded by `.gitignore`, so the demo run referenced by the README is not reproducible.
- 57 tests, 1 failing, because **the system proxy hijacked 127.0.0.1** (not a logic bug) — which incidentally shows that the product cannot fetch intranet/local addresses in a proxy environment.
- No git repository, CI, or lint.

---

## 2. How we compare with similar projects: strengths and weaknesses

The field splits into three categories — "generation / evaluation / verification"; first-hand material is in the competitor dossier.

### 2.1 Versus report generators (GPT Researcher, STORM, Open Deep Research, ChatGPT/Kimi Deep Research)

| Dimension | Them | Us |
|---|---|---|
| Report quality | Model capability + leaderboard rank, with unlimited budget | **Clearly weaker**, only a skeleton + tables |
| Citation traceability | Yes (links, source list) | Yes, plus **per-claim verdicts + local snapshots** |
| Claim-level verification | ❓ Not promised by any official documentation | **Core capability** |
| Number/scope/freshness checks | No | Yes (after this round of hardening) |
| Re-verifiability | Artifacts are bound to the session (OpenAI explicitly deletes outputs when a conversation is deleted), and web pages change | Snapshots + hashes + a run manifest, re-verifiable offline |
| Local/open | Partly Apache-2.0 | Fully local, MIT, zero dependencies |

**Verdict: there is no opportunity in the report-generation space.** Supply is saturated (gpt-researcher 30,878★, STORM 31,941★, deer-flow 85,731★, as of 2026-11-24), cost is close to zero (GPT Researcher reports ~$0.4 per run), and the scoring dimension is "report quality" — a competition of model budgets.

### 2.2 Versus evaluation frameworks (FActScore / ALCE / RAGAS / RefChecker / DeepResearch Bench)

They turn claim-level verdicts into **measurement science**: they give a system a score that is used for ranking.
- Different input assumptions: FActScore needs a Wikipedia dump (18GB, 8 hours to build the database), ALCE needs a 31GB index + an 80GB GPU; the user's problem is the open web.
- Different outputs: **a score cannot be signed; an evidence pack can**.
- The time dimension is missing: they evaluate "does the web page support this right now", and results are not reproducible once the page changes; DRB fetches live but does not store snapshots.
- The maintenance curve is broken: academic repos stopped in 2024–2025, while the agent side continued to 2026-11.

**Verdict: they prove that "claim-level verdicts are a trustworthy measurement instrument", but they have not turned it into a forensic tool.** That is exactly our position.

### 2.3 Versus commercial deep research

Traceable ≠ verifiable. ChatGPT's boundary is stated clearly in its official documentation: citations + sources used + activity history + three export formats, **without a single sentence promising a per-claim truth verdict**, and deleting a conversation deletes its artifacts. On the Chinese side (Kimi / Metaso), the focus is generation quality and reasoning steps, with no promise of evidence retention.

### 2.4 Our real strengths and weaknesses

**Strengths (verifiable differentiation)**
1. **The three artifacts land together**: claim → verdict → source → original-text span → local snapshot with hash → run manifest. The competitor research did not find any product delivering all layers at once.
2. **Determinism first**: numeric boundaries, units, periods, verbatim quote matching, direction-word consistency, cross-source conflicts — all judged in code, spending no tokens, reproducible.
3. **writer ≠ judge**: the reviewer cannot see the report or the author's reasoning, only the claim + quote + snapshot. A third party can attest to this.
4. **Quotes are cut from the snapshot by the program**: in the new `audit` engine the quote is `snapshot[start:end]`, which eliminates "hand-copied quote errors" at the root.
5. Local-first, zero dependencies, no model lock-in; any CLI / OpenAI-compatible model can serve as the reviewer.

**Weaknesses (must be acknowledged)**
1. Report generation is far weaker than dedicated tools → should not compete head-on.
2. No public benchmark or quantitative metrics → `bench/` starts to fill this gap in this round.
3. Single-person project, no git/CI/packaging → this round adds portability and packaging.
4. Semantic verdicts for Chinese-language content still need an LLM second review (determinism can only judge "numbers/direction/provenance").

---

## 3. Target users: who exactly

### 3.1 Primary target (the single priority)

**The "signer" of Chinese-language research reports — someone who writes with AI but is accountable for the report's content.**

Concrete personas and scenarios:

| Persona | How they work today | Real pain | What we deliver |
|---|---|---|---|
| Industry / consulting analyst | Kimi/ChatGPT produces a draft → manual spot-check of 3–5 links → deliver to the client | Cannot produce evidence when the client asks where a number came from; no time to spot-check 30 links | Sentence-by-sentence verification table + the original quote for every number + an exportable evidence pack |
| Investment / due-diligence researcher | Cross-compares multiple research reports | The same metric has conflicting numbers across sources, and the scope is hard to pin down | Cross-source conflict list + scope notes |
| Content editor / operations lead | Editors write with AI, humans review before publishing | Citations may be fabricated; no accountability if something goes wrong | Pre-publication gate: a non-zero exit from `vr audit` blocks the release |
| Compliance / risk reviewer | Receives reports and spot-checks them | Cannot review at low cost | An offline re-verifiable manifest + snapshot hashes |

Common trait: **they do not want "more content"; they want "something they can produce when questioned"**. They are already using AI; what they lack is exactly the layer between the report and the evidence.

### 3.2 Delivery form: agent-first, not CLI-first

Primary users will not type `python scripts/run.py`. The right form is: in their agent (Claude Code / Cherry Studio / DeepSeek Harness) they say "use VeriResearch to verify this report", the agent calls `vr audit`, reads `audit.md` back to them item by item, and hands them the repair actions to confirm.
→ This determines three things: it must install with a single `pip install` command; it must be callable as a skill; the output must be a **human-readable list**, not JSON.

### 3.3 Secondary targets

- **Developers of AI research products**: use VeriResearch as an "evidence layer / citation-accuracy baseline" (`bench/` + `conflicts.py` are directly callable).
- Media, NGOs, and law firms that need "report fact-checking" (open-web scenarios, not dependent on structured databases).

### 3.4 Explicitly not served (written down as non-goals to prevent drift)

- People who want "one-click research report generation" — use Kimi / GPT Researcher / OpenAI Deep Research.
- People who want "academic literature reviews / paper search" — use Elicit / Consensus.
- People who want "general-purpose multi-agent orchestration / agent leaderboards" — that is someone else's battlefield.
- People who want "automatic rewriting of the body text" — we only provide an action list and do not write on the user's behalf.

---

## 4. Product definition (from v0.2)

**In one sentence**: `vr audit report.md` → a list of "what in this report does not hold up" plus a re-verifiable evidence pack.

### Input → output

```
Input: a report (.md/.txt/.html) + the links/reference list inside the report (or specified via --urls)
Output: runs/<ts>-audit-<slug>/
      outputs/audit.md            ← human-readable: risk-ranked list + suggested actions
      outputs/audit.json          ← machine-readable: structured conclusions
      outputs/conflicts.md/json   ← cross-source scope conflicts
      claims/claims.verified.jsonl← per-claim claim + verdict + quote + evidence level
      outputs/verification.md     ← deterministic verification details
      snapshots/                  ← runtime snapshots (with sha256)
      sources.jsonl / manifest.json
```

### Five verifiable conclusions (the boundary of the product promise)

1. **Is there a citation**: do assertions containing numbers carry a source (the most common disease of AI reports).
2. **Is the citation misattributed**: the number is not in the source the report cites, but is in another source → report "should be sX".
3. **Is the number present in the source**: fabricated or misaligned numbers are judged `not_found`.
4. **Are direction and scope consistent**: the source says "decline" and the report says "growth" → deterministically judged `contradicted`.
5. **Do multiple sources contradict each other**: same unit, same period, same metric, different values across sources → a conflict list (it does not decide who is right, only requires the scope to be stated side by side).

### Not promised (written into the report's "Method and boundaries")

- It does not prove sufficiency of evidence, reasonableness of sampling, or quality of argument.
- It does not judge qualitative assertions (sentences without numbers are only listed as "needs human/LLM review").
- It does not automatically rewrite the body text.
- It does not guarantee that the web page will still look the same in the future — but the snapshot guarantees that "it was so at the time" can be re-verified.

---

## 5. Metrics (the part that can be promised externally)

| Metric | Target | Measured (`bench/`, 2026-11) | Measurement method |
|---|---|---|---|
| Injected-error detection rate | ≥ 90% | **11/11 (100%)** | 9 core cases: fabricated number / misattribution / direction reversal / unit-period mismatch / missing citation / scope conflict |
| False-positive rate | ≤ 10% | **1/16 (6.25%)** | 16 correctly-cited controls (strict supported standard; 1 cross-language downgrade counted as a false positive) |
| Known capability limits | — | **4/6 reach expectation** | The remaining 2 are covered by V3 semantic review: rounding only downgrades, and comparative direction needs a model verdict (a host subagent was measured to judge contradicted) |
| Deterministic coverage | ≥ 80% of fact sentences need no model | ~100% (every `audit` claim has its quote generated by the deterministic pipeline) | share of claims with `quote_origin=auto` |
| Time per report | ≤ 3 minutes (excluding network fetch time) | 3–5 seconds (3 real sources, 8 assertions) | audit end-to-end |
| Model calls | 0 by default | 0 | deterministic verification + optional LLM review |

**Measurement caveat**: the recall/false-positive numbers above come from **9 cases written by the author**, which can only prove that "the implementation has not regressed noticeably"
and cannot be used as an external promise. They may be cited externally only after v0.3 expands the set with 20–50 external real reports (Kimi / GPT Researcher / human-written).

---

## 6. Roadmap

| Version | Content | Status |
|---|---|---|
| v0.2 (this release) | `audit` as the main entry; cross-source conflict detection; verification hardening (direction/negation, hash, status, coverage); portability (paths/packaging/`vr` command); positioning documents and audit dossier | Done |
| v0.2.1 | Public benchmark (`bench/`, 9 core + 5 boundary cases); hash-root anchoring + ledger tamper detection; duplicate content no longer poses as independent corroboration; `published_at` month fix; self-check wiring; `llm_verify` excerpt standard and stale-verdict warnings | Done |
| v0.3 | Expand the benchmark with 20–50 external real reports; LLM semantic review wiring (the V3 default path); PDF/docx input; `repair` generates rewrite candidates and reruns | Planned |
| v0.4 | Team mode: batch verification of multiple reports, source-library reuse, review-workflow records | Planned |
| v1.0 | Two-host validation (Claude Code / Cherry / DSH) + 3 real-task benchmarks + a public citation-accuracy metric | Planned |

---

## 7. What we will not do (explicit trade-offs in this round)

1. No longer promote "generating verifiable reports" as the main capability — report generation is demoted to a secondary entry point.
2. No general-purpose multi-agent orchestration / agent leaderboards.
3. No SaaS, no account system, no cloud storage.
4. No automatic rewriting of the body text.
5. We do not aim to "replace human judgment", only to "make human judgment targeted".
