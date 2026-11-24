---
name: source-policy
description: Choose and grade sources for verifiable research. Use when deciding which source to trust, how fresh it must be, how to handle conflicting official figures, and when a source is good enough to support a claim.
version: 0.1.0
license: MIT
---

# Source Policy

A source is not a URL. A source is a **retrieved artifact** with a publisher, a
date, a scope, and a snapshot. Grade the artifact, not the domain name.

## Source tiers

| Tier | Examples | Use |
|---|---|---|
| A. Primary | Regulator filings, official statistics, company annual reports, standards, court documents, raw datasets | Preferred for facts and numbers |
| B. Institutional | Industry associations, research institutes, universities, multilateral organizations | Acceptable, but record methodology and scope |
| C. Quality media | Major outlets with named reporters and corrections policy | Use for events and context; prefer A/B for numbers |
| D. Trade/self-media | Company blogs, PR, newsletters, aggregators, SEO sites | Only for leads; not for facts without A/B corroboration |
| E. Social/user-generated | Forums, social posts, wikis, AI summaries | Never a factual source; use as a pointer only |

## Freshness

- Default window: 18 months for market/competitive facts.
- Financial and regulatory facts: use the latest reporting period; record the
  period, not just the publication date.
- Historical facts: no freshness limit, but record the original date.
- If a newer source contradicts an older one, show both and explain the change.

## Scope and definitions

Before using a number, record:

- who measured it (publisher);
- what was measured (revenue, GMV, users, MAU, cumulative users);
- where (country/region);
- when (period);
- how (methodology, sample, estimated vs official).

Never mix:

- revenue vs market size vs GMV;
- MAU vs registered users vs cumulative users;
- parent company vs subsidiary;
- calendar year vs fiscal year;
- estimated vs reported.

If two official figures conflict, do not average them. Put both in the claim
ledger, with their definitions, and let the report state the conflict.

## Snapshot rules

- Fetch during the run; save the snapshot and its sha256.
- Record the final URL after redirects.
- Record the access time and the method (scrapling/urllib).
- If the page is paywalled, login-gated, or dynamic: record the limitation; do
  not pretend it was read.
- Do not store full copyrighted content beyond what is needed for verification;
  keep quotes short and cite the source.

## Red flags

- A number appears only in a chart image or a social post.
- A media article cites "data shows" without naming the dataset.
- A press release reports a different number than the annual report.
- A source has no date, no author, or no methodology.
- A page was updated after the fetch; the snapshot is the evidence.
