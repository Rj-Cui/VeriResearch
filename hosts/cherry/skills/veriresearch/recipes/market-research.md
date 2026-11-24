# Recipe: Market / Competitive Research

Use this recipe for a market, category, or competitor report that needs
checkable citations.

## Task card

- Scope: category, geography, period, audience.
- Perspective: market size, platform competition, entry decision, or
  investment.
- Output: Markdown report, 1,200–2,000 Chinese characters, comparison table.
- Freshness: 18 months by default; state the period for every number.
- Assistance: reuse a project, start a new project, or one-off.

## Subquestions (3–7)

1. Market size and growth: which definitions exist, and what are the official
   figures?
2. User/reader structure: MAU vs registered vs cumulative; paid vs free.
3. Supply: who produces, what subgenres, what signing/ranking policies?
4. Competition: at least 5 players; compare model, scale, supply, strengths,
   weaknesses.
5. IP/adjacent revenue: adaptation, short drama, overseas, licensing.
6. Risks: AI content, regulation, homogenization, acquisition cost.
7. Judgment: which supply chain is worth entering, and why? Label as inference.

## Source plan

- A-tier: regulator, statistics bureau, industry association, annual reports,
  exchange filings.
- B-tier: research institutes, universities, multilateral reports.
- C-tier: quality media for events and context.
- D/E: leads only; never facts without A/B.

## Agent assignment

| Step | Executor | Why |
|---|---|---|
| Discover | local search | 0 agent turn, reproducible |
| Fetch | scrapling local tool | deterministic, snapshot + hash |
| Extract claims | cheap/fast model | structured JSON |
| Analyze | strong reasoning model | compare, resolve conflicts |
| Draft | strong writing model | structure and language |
| Verify | different model family | independent judgment |

## Acceptance

- 5+ competitors, one comparison table.
- Every factual sentence has a claim id.
- Every factual claim has a snapshot and a quote.
- Conflicting official figures are shown, not averaged.
- Inferences are labeled.
- Report length 1,200–2,000 Chinese characters unless overridden.

## Known pitfalls (from the 2026-11-20 东玄 test)

- A single retrieve node for all platforms exceeds an agent's turn limit. Split
  by platform/source, not by paragraph.
- A prompt that contains the full report brief but asks for "URL list only" is
  contradictory. Separate the brief from the output contract.
- Searching "东方玄幻" can misroute to `western-fantasy-literature`; use an
  explicit skill whitelist or `skill: none`.
- Worker transcripts must be persisted; 6/7 empty JSONLs breaks the audit trail.
- URL existence is not evidence; fetch and snapshot before citing.

## Last run metrics

- Run:
- Time:
- Main-model calls:
- Claims: supported / partial / not_found:
- Human corrections:
