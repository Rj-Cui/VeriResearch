---
name: citation-style
description: Write reports from a claim ledger with stable citation ids, fact/inference labels, and an evidence table. Use when drafting or revising a VeriResearch report so every factual sentence maps to a claim and a source snapshot.
version: 0.1.0
license: MIT
---

# Citation Style

The report is a view of the claim ledger. Do not write facts that are not in the
ledger.

## Claim ids

- Every claim has an id: `c1`, `c2`, ...
- In the report, cite as `[c12]`.
- One sentence can cite multiple claims: `[c12][c13]`.
- A paragraph should not have more claims than it can explain; split instead.

## Fact vs inference

- **Fact**: supported by a quote in a snapshot. Cite the claim id.
- **Inference**: your judgment from facts. Label it inline: `（推断）` or
  `(inference)`. Do not give it a factual citation.
- **Estimate**: a number from a media estimate or model. Label `（估计）` and
  cite the source that made the estimate.

## Report structure

1. **Summary** — 3–5 sentences, each backed by a claim.
2. **Market/background** — definitions, scope, key numbers.
3. **Comparison/analysis** — table first, prose second.
4. **Conflicts and scope** — list conflicting official figures and their definitions.
5. **Trends/judgment** — clearly labeled inference.
6. **Conclusion** — no new facts.
7. **Sources** — source table; claim table is in the evidence pack.

## Claim table

The evidence pack includes:

| ID | Claim | Verdict | Source | Quote |
|---|---|---|---|---|
| c12 | 2025 营收 574.72 亿元 | supported | s3 | “2025 年……574.72 亿元……” |

## Hard rules

- No factual sentence without a claim id.
- No claim id without a snapshot.
- No mixing of scopes in one sentence.
- No silent choice between conflicting figures.
- No citation to a page you did not fetch.
- No inference disguised as a fact.
