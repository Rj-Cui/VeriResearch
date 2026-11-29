# PROJECT: VeriResearch / Verifiable Research

> Positioning decision: `docs/STRATEGY.md`; technical audit: `docs/AUDIT-2026-11.md`.

## In one sentence

**A verifiability audit for research reports that are already written**: it turns "which sentences in this report do not hold up" into a list where every item can be clicked through to the verbatim snapshot, plus an evidence pack that a third party can re-verify offline.

## Problem

- In AI-written reports, citations may be added after the fact, URLs may never have been fetched, and numbers may be stitched together across different scopes.
- Existing deep research products are good at generating and bad at proving; users have no time to spot-check 30 links by hand.
- When a client / manager / auditor asks "where did this number come from", there is nothing to show.
- Existing verification tools are either benchmarks that score a system (a score is not evidence) or depend on a structured authoritative database (which cannot be ported to the open web).

## Product

**Main entry point: `vr audit report.md`** — give it a report plus its link/reference list, and it outputs:

```
runs/<ts>-audit-<slug>/
  outputs/audit.md            # 人读：按风险排序的问题清单 + 建议动作
  outputs/audit.json          # 机读：结构化结论
  outputs/conflicts.md/json   # 跨来源口径冲突
  outputs/verification.md     # 确定性核查明细
  claims/claims.verified.jsonl# 逐条 claim + verdict + 引文 + 证据级别
  snapshots/                  # 运行时快照（带 sha256，离线可复验）
  sources.jsonl / manifest.json
```

Five verifiable findings:

1. whether assertions containing numbers **carry a citation**;
2. whether a citation **points at the wrong source** (the number lives somewhere else);
3. whether **the number is in** the cited source at all (fabricated / serially copied);
4. whether **direction and scope agree** (the source says it fell, the report says it grew);
5. whether multiple sources **contradict each other** (same unit, same period, same metric, different values).

**Secondary entry point: `vr run --query/--urls --claims`** — build an evidence-backed report skeleton from scratch, for your own research process; this is not the main battlefield.

## Target users

Primary target (the only priority): **teams that write research reports with AI but have to sign off on the content**.

- Industry research / consulting analysts: AI writes the first draft, and before delivery they must be able to answer "where did this number come from".
- Investment / due-diligence researchers: they cross-compare several research reports and need to explain scope differences clearly.
- Content editors / heads of operations: a pre-publish gate where a non-zero exit from `vr audit` blocks the release.
- Compliance / risk review: they need an evidence pack that can be re-verified offline, not yet another link.

Delivery is **agent-first**: the user says "use VeriResearch to audit this report" inside Claude Code / Cherry Studio / DeepSeek Harness, and the agent calls `vr audit` and reports back claim by claim. The CLI is the engine, not the interface.

Secondary target: developers of AI research products (treating VeriResearch as an evidence layer / citation-accuracy baseline).

Explicitly not served: people who want one-click research report generation (use Kimi / GPT Researcher / OpenAI Deep Research); people who want academic literature reviews (use Elicit / Consensus); people building general-purpose multi-agent orchestration or agent leaderboards.

## Scope

- Fact-checking of existing reports (AI-generated or human-written).
- Building evidence chains for market / competitor / policy / due-diligence reports.
- Cross-source scope-conflict detection.
- Reuse of domain knowledge bases and source policies.

## Non-goals

- A general-purpose multi-agent orchestration platform.
- Agent leaderboards / a general scoring platform.
- SaaS, account systems, cloud storage.
- Automatically rewriting the body text (it only gives an action list; it does not write for you).
- Replacing a human's final judgment.

## Core metrics

| Metric | Target | Measured (2026-11, `bench/`) |
|---|---|---|
| Injected-error detection rate | ≥ 90% | 11/11 (100%, 9 cases written by the author) |
| False-alarm rate | ≤ 10% | 1/16 (6.25%) |
| Known capability boundaries | Stated openly, not glossed over | 4/6 meet expectations (2 still need an LLM) |
| Every claim has V1–V3 evidence | 100% | verification.json |
| Quote match rate | ≥ 90% | share of quote_match=exact (quotes produced by audit are exact by construction) |
| `not_found` in the factual part of the body | 0 | the "failed verification" section of report.md is empty |
| Time per report | ≤ 3 minutes (excluding network) | 3–5 seconds (3 sources, 8 assertions) |
| Model calls by default | 0 | 0 |

## Architecture

```
# 核查（主）
report.md + links
  -> parse blocks/sentences -> resolve references
  -> fetch snapshots (deterministic, hash)
  -> numeric anchors -> quote localization (verbatim slice of snapshot)
  -> claim ledger (auto) -> deterministic verify -> conflicts
  -> audit.md + evidence pack

# 研究（辅）
brief -> plan -> discover -> fetch -> extract claims(host agent) -> draft
      -> independent verify -> repair -> evidence pack
```

- Multiple agents are used only for: parallel source collection and independent verification.
- Fetching goes through local Scrapling / urllib, with 0 agent turns.
- Verification runs in claim batches, not per report section.
- The knowledge base is retrieved on demand, never injected wholesale.

## Relationship to SuperAgent

`D:\SuperAgent\superagent-local` is kept as the laboratory and reference implementation. VeriResearch borrows only its writer/judge separation, self-check, run folder, Scrapling fetching, and source ledger patterns; it does not port over the general-purpose orchestrator.

## Roadmap

1. v0.1 (done): CLI + claim schema + parallel fetching + fan-out + snapshots + deterministic verification + independent LLM verification + report skeleton + host packages.
2. v0.1.2 (done): evidence-chain hardening (snapshot path containment, hash recomputation, number boundaries, published_at, ambiguous, SSRF, quote_match, source independence, concurrent verification, repair plans).
3. **v0.2 (done, positioning shift)**: `audit` as the main entry point (report → claim ledger → evidence pack); cross-source scope-conflict detection; verification hardening (direction/negation consistency, text overlap, hash and status honesty, the unsafe definition); portability (path resolution, packaging, the `vr` command); positioning and audit documents.
4. **v0.2.1 (done)**: public benchmark `bench/` (9 core + 5 known-boundary cases, reproducible offline); hash root written into the manifest + ledger tamper detection; duplicate content no longer posing as independent corroboration; `parse_date` month fix; self-check wired up; `llm_verify` excerpt policy unified and stale-verdict warnings.
5. **v0.3 (planned)**: expand the benchmark with 20–50 external real reports; wire in LLM semantic verification (V3 as the default path); PDF/docx input; `repair` generates rewrite candidates and re-runs.
7. v0.4: team mode (batch verification of many reports, source-library reuse, review-workflow records).
8. v1.0: validation on two hosts + benchmarks for 3 real tasks + a public citation-accuracy metric.
