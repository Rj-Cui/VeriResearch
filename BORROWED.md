# What We Borrow and What We Don't

This document records which peer projects VeriResearch looked at, what we borrowed, and why we did not copy them wholesale.
Principle: borrow mechanisms, not complexity; anything that can be done deterministically is not handed to a model.

## 1. Retrieval and fetching

| Source | Borrowed | Not copied |
|---|---|---|
| GPT Researcher | Parallel fetching, source aggregation, report citation structure | The stack of spinning up an agent for every small step; no claim-level verification |
| Open Deep Research | Breadth/depth budgets, concurrency caps, context compression | Framework dependency, cloud API lock-in |
| STORM | Multi-perspective questioning, outline before writing, source binding | Encyclopedia-style long articles; weak fact-checking |
| Firecrawl / Crawl4AI | JS rendering, Markdown capture, productized ideas for concurrent fetching | Using them as default dependencies; Scrapling is still the default |
| Trafilatura / Readability | Main-content extraction, stripping navigation/boilerplate | Not forced as an install; we currently use the built-in HTML parser |
| Scrapling | Local deterministic fetching, stealth fetch | Handing fetching over to an agent |

VeriResearch's default policy: **local Scrapling fetching in parallel (0 agent turns)**, rate-limited per domain, with retries and content-hash deduplication. Agent fetch is used only when the local path cannot get the page (login walls, GUI, special JS).

## 2. Orchestration and state

| Source | Borrowed | Not copied |
|---|---|---|
| LangGraph | Explicit state, checkpoint/resume, human-in-the-loop | Adding a framework dependency; VeriResearch uses a fixed research pipeline |
| OpenAI Agents SDK | Tracing, guardrails, structured output | Vendor lock-in; the verifier can be any CLI/API |
| Anthropic Claude Code | Progressive skill disclosure, subagents, plugins as distribution | Competing with native host capabilities; VeriResearch stays a thin shell |
| Google ADK / A2A | Cross-agent interoperability, protocol standardization | Inventing an agent communication protocol; currently local CLI only |
| MCP | Tool-interface standardization | Treating MCP as an orchestration layer |

## 3. Verification and evidence

| Source | Borrowed | Not copied |
|---|---|---|
| FActScore / RAGAS / AttrScore | Claim decomposition, groundedness, citation precision/recall | Text similarity alone; VeriResearch uses snapshot + quote + verdict |
| Elicit / Consensus / NotebookLM | Claim tables, click-through to the source text, source-grounded UX | Closed cloud, not exportable; VeriResearch outputs a local evidence pack |
| Compliance audit practice | Data lineage, reproducibility, tamper-evident logs | Delivering only a report, never an evidence pack |

## 4. What we deliberately do not borrow

- General-purpose multi-agent orchestration platforms (the battlefield of LangGraph/CrewAI/native host features).
- Agent leaderboards / general scoring platforms (they go stale fast and do not match the task).
- Silently downloading or executing unknown agents/plugins (supply-chain risk).
- A 24KB SKILL.md plus a 17k-line orchestrator (maintenance heft, not product heft).
- Making multi-agent universal (we use it in exactly two places: parallel source collection and independent verification).
- Free-quota arbitrage / CLI quirks (fragile, and carries ToS risk).
- Treating a URL as evidence (a snapshot + a quote is mandatory).
- Knowledge bases without provenance or expiry.

## 5. Borrowings already in place

- Parallel fetch workers + per-domain rate limiting + retries + content-hash deduplication (the GPT Researcher / Open Deep Research approach).
- Task-level fan-out: one agent per site/subtask, independent tasks run in parallel (planner → parallel workers).
- A fixed research pipeline + claim ledger (no LangGraph dependency).
- An independent LLM verifier that reads only the claim + snapshot (the claim-level approach of FActScore/RAGAS).
- A thin host shell (Claude Code plugin / Cherry skill) that does not copy the runtime.
- Local-first, determinism-first, evidence-pack-first.
