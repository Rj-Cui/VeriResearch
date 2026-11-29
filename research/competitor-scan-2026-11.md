# VeriResearch vs. competitors and academic tools (scan date 2026-11-24)

## Method and labeling conventions

- **Fetch channels**: from this machine, fetch to `github.com` / `api.github.com` / `raw.githubusercontent.com` / huggingface / perplexity / elicit / scite all failed or returned 403. The channels actually available were: `cdn.jsdelivr.net/gh/` (GitHub README mirror), `ungh.cc` (GitHub API mirror, returns real stars/pushedAt), `openai.com` / `help.openai.com` / `support.claude.com` / `moonshotai.github.io` / `metaso.cn` / `consensus.app` / `hn.algolia.com`.
- **Symbol conventions**: ✅ = stated explicitly in official docs/README → verifiable fact; ⚠ = officially stated but self-assessed/heuristic → vendor claim; ❓ = not mentioned in official material (**not the same as nonexistent**, only means "not promised"); — = fetch failed, unverified.
- **Timestamps**: stars/pushedAt taken from ungh.cc around the 2026-11-24 scan time.

## Verified first-hand sources (URL → key points)

**Generation (open source)**

1. https://cdn.jsdelivr.net/gh/assafelovic/gpt-researcher@master/README.md → describes itself as "the first open deep research agent", produces 2000+ word reports with citations, aggregates 20+ sources, exports to PDF/Word; self-reported deep research ~5 minutes / ~$0.4 per run.
2. https://ungh.cc/repos/assafelovic/gpt-researcher → 30,878 stars, pushedAt 2026-11-23.
3. https://cdn.jsdelivr.net/gh/stanford-oval/storm@main/README.md → STORM/Co-STORM generates Wikipedia-style long articles with citations; FreshWiki has 100 articles; the official research preview says "70,000+ users" (vendor claim).
4. https://ungh.cc/repos/stanford-oval/storm → 31,941 stars, pushedAt 2025-09-30 (no pushes for nearly 14 months).
5. https://cdn.jsdelivr.net/gh/langchain-ai/open_deep_research@main/README.md → a deep-research agent configurable over multiple models/searches/MCP; self-reported Deep Research Bench total score 0.4344, rank 6; self-reported cost of running the default configuration on the 100-question evaluation: $45.98 / 58M tokens.
6. https://ungh.cc/repos/langchain-ai/open_deep_research → 12,672 stars, pushedAt 2026-08-10.
7. https://ungh.cc/repos/dzhng/deep-research → 19,916 stars, official description "the simplest implementation of a deep research agent" (**README not read**, details unverified).
8. https://ungh.cc/repos/bytedance/deer-flow → 85,731 stars, official description "long-horizon SuperAgent harness" (**README not read**).
9. https://ungh.cc/repos/jina-ai/node-DeepResearch → 5,248 stars, official description "keeps searching/reading/reasoning until it finds the answer or exceeds the token budget".

**Commercial products (official pages)**

10. https://help.openai.com/en/articles/10500283-deep-research-in-chatgpt → original text: "All deep research outputs include citations or source links so you can verify the information"; the report page has sources used + activity history; exports to Markdown/Word/PDF; "Deleting the chat also deletes its associated deep research outputs" (no standalone artifact retention).
11. https://openai.com/index/introducing-deep-research/ → released 2025-02-02 (body truncated; only the title/date were captured).
12. https://support.claude.com/en/articles/11088861-use-research-on-claude → Research is multi-round progressive search; requires a paid plan and web search enabled; on mobile it only uses the web, not connectors, and cannot use local MCP tools; **the whole page never mentions per-claim citation verification** (❓).
13. https://moonshotai.github.io/Kimi-Researcher/ → official: 23 reasoning steps on average, 200+ URLs explored per task, 70+ searches per trajectory; HLE Pass@1 26.9%, xbench-DeepSearch 69%; "All Kimi-Researcher results were evaluated using o3-mini" (the judge is o3-mini).
14. https://metaso.cn/ → only "没有广告，直达结果" ("no ads, straight to results") and entries for slides/upload files/API were captured from the Metaso homepage; it is an SPA, so feature details could not be verified.
15. https://consensus.app/ → only the site title is returned (SPA); no feature claims obtained.

**Academic evaluation / verification**

16. https://cdn.jsdelivr.net/gh/shmsw25/FActScore@main/README.md → atomic-fact-level factual precision; default knowledge source = Wikipedia 2023/04/01, building the database takes about 8 hours (18GB); self-reported about $1 / 100 sentences; Pearson 0.99 between the two estimators; the released data covers only people's bios (prompt "Tell me a bio of &lt;entity&gt;").
17. https://ungh.cc/repos/shmsw25/FActScore → 465 stars, pushedAt 2025-04-13.
18. https://cdn.jsdelivr.net/gh/princeton-nlp/ALCE@main/README.md → benchmark for citation quality evaluation (ASQA/QAMPARI/ELI5), dimensions = fluency/correctness/citation quality; the retrieval side requires a self-built DPR/GTR index (about 31GB; an 80GB GPU to build it).
19. https://ungh.cc/repos/princeton-nlp/ALCE → 532 stars, pushedAt 2024-10-09.
20. https://cdn.jsdelivr.net/gh/explodinggradients/ragas@main/README.md → an evaluation toolkit for RAG/LLM applications (LLM-based + traditional metrics + test-set generation), Apache-2.0, requires your own dataset.
21. https://ungh.cc/repos/explodinggradients/ragas → the repo has migrated to `vibrantlabsai/ragas`, 16,412 stars, pushedAt 2026-11-14.
22. https://cdn.jsdelivr.net/gh/amazon-science/RefChecker@main/README.md → splits claims into knowledge triplets, three states Entailment/Neutral/Contradiction + three aggregation rules; includes "evidence localization" (embedding cosine similarity aligning to the original span); **ships a Limitations section** (triplet extraction is sampling-based, localization is unstable, using an external search agent is "clearly unprincipled").
23. https://ungh.cc/repos/amazon-science/RefChecker → 437 stars, pushedAt 2025-05-16.
24. https://cdn.jsdelivr.net/gh/Ayanami0730/deep_research_bench@main/README.md → DRB: 100 PhD-level tasks / 22 fields; two metrics, RACE (report quality, LLM-as-judge) and FACT (extract statement-URL pairs → dedupe → fetch with Jina + LLM judge whether the source supports it → citation accuracy / effective citations); evaluation needs a GPT-5.5 key + Jina key, and leaderboard submission is by **email**; self-reported agreement between the new GPT-5.5 judge and humans 71.82% vs 68.78% between humans.
25. https://ungh.cc/repos/Ayanami0730/deep_research_bench → 853 stars, pushedAt 2026-09-29.
26. https://ungh.cc/repos/vectara/hallucination-leaderboard → 3,329 stars; a leaderboard measuring hallucination when summarizing short documents.
27. https://hn.algolia.com/api/v1/search?query=%22citation%20verification%22&tags=story → only 1 hit at HN story level: OpenJuris (legal case-law citation verification, vertical structured corpus).
28. https://hn.algolia.com/api/v1/search?query=deep%20research%20citations&tags=story → two kinds of user complaints: Gemini DR "cites the same batch of SEO blogspam lists" (Ask HN, 17 comments); a Show HN project claims it "marks every claim [OK]/[??]/[NO] and attaches a complete verification report" (**author's own claim, not audited**).

## Comparison table A: report generation + commercial deep research

| Dimension | GPT Researcher | STORM/Co-STORM | Open Deep Research | ChatGPT Deep Research | Claude Research | Kimi-Researcher |
|---|---|---|---|---|---|---|
| Product form | open-source framework + CLI/frontend + MCP + Claude Skill | open-source library + research preview site | open-source agent (LangGraph) | feature inside a SaaS | feature inside a SaaS | closed model capability (inside the product) |
| Core output | report with citations (PDF/Word) | Wikipedia-style long article | report with citations | report + source list + activity history, exports MD/Word/PDF | research report (inside the conversation) | answers/research results |
| Saves source snapshots | ❓ | ❓ (output directory only) | ❓ | ⚠ no standalone artifact: deleting the chat deletes the output | ❓ | ❓ |
| Claim-level verification | ❓ | ❓ | ❓ (only in its benchmark evaluation) | ❓ (only promises "you can open the sources and check yourself") | ❓ | ❓ |
| Quote-to-source matching | ⚠ "source-track each resource" | ⚠ citation list | ❓ | ⚠ links to the original text, no quote matching | ❓ | ⚠ cited by number [^n] during reasoning |
| Number/scope/freshness checks | ❓ | ❓ | ❓ | ❓ | ❓ | ❓ |
| writer≠judge | ❓ | ❓ | ❓ | ❓ | ❓ | ⚠ "cross-validation" during RL is the same model's behavior |
| Openness/local-first | ✅ Apache-2.0, can run locally | ✅ open source, can run locally | ✅ open source, can run locally | ❌ closed SaaS | ❌ closed SaaS | ❌ closed |
| Target users | developers/self-hosted | writers/researchers pre-writing | developers/evaluators | general paid users | general paid users | general paid users |
| Self-reported cost/limits | self-stated "experimental…NOT a recommendation to use in academic or research papers" | self-stated "cannot produce publication-ready articles" | self-reported evaluation: $45.98 / 58M tokens for 100 questions | regional/plan restrictions | cut-down on mobile, cannot use local MCP | results vary with tool usage (official footnote) |

## Comparison table B: evaluation frameworks / verification tools

| Dimension | FActScore | ALCE | RAGAS | RefChecker | DeepResearch Bench (FACT) | Vectara LB |
|---|---|---|---|---|---|---|
| Form | Python package/CLI | research code + benchmark | evaluation library | library + CLI + demo site | benchmark leaderboard | leaderboard |
| Core output | factual precision score | citation quality score | metric scores | three-state labels + original-text evidence localization | citation accuracy / effective citations | hallucination rate |
| Verification granularity | atomic facts | sentence/citation | application-level metrics | knowledge triplet | statement-URL pairs | document-summary level |
| Requires pre-built corpus | ✅ Wikipedia dump (replaceable) | ✅ DPR/GTR index 31GB | ✅ your own dataset | ⚠ can supply documents or use Google search | ⚠ requires Jina fetching | ✅ documents |
| Re-verifiable (snapshots) | ⚠ relies on the frozen 2023-04-01 dump | ❌ | ❌ | ❌ | ❌ fetches live pages | ❌ |
| Judge | ChatGPT / Inst-LLaMA+NPM | NLI + QA model | LLM | LLM/NLI/AlignScore | LLM (GPT-5.4-mini) | LLM |
| Users | researchers | researchers | RAG developers | researchers | leaderboard submitters (email + API key) | people choosing a model |
| Known weaknesses (with sources) | released data covers only people's bios; needs a large knowledge source/model of your own | extremely heavy retrieval infrastructure | metrics depend on an LLM | self-described: triplet sampling, unstable localization, external search agent "unprincipled" | high submission friction, not reproducible (the web changes) | only measures summary hallucination |

## Where the three kinds of players draw their product boundary

**1) Report generation (GPT Researcher / STORM / Open DR / ChatGPT / Claude / Kimi)**
Boundary: they treat the "research report" as the deliverable and "citations" as readability decoration and a credibility signal. ChatGPT states this boundary most clearly — it promises citations + sources used + activity history + three export formats, but **never promises to judge claim by claim whether something is true**, and it has no artifact independent of the session (deleting the chat deletes the output). STORM itself admits it cannot write a publication-ready article; its positioning is "pre-writing". GPT Researcher's "reduce bias" strategy is written into a disclaimer; it is the heuristic "crawl more sites → take the most common" (vendor claim), not an evidence method.

**2) Evaluation frameworks (FActScore / ALCE / RAGAS / RefChecker / DRB)**
Boundary: they answer "what is this system's overall score", not "is this claim true, where is the evidence, will I still be able to check it next year". Their input assumption is "give me a document set or a knowledge source", whereas real research starts from the open web. Their output is a score or a leaderboard rank, not an evidence artifact you can hand to a client or to compliance. DRB's FACT is the closest public implementation of "claim-URL support verification" in the whole market, but it exists as a **benchmark submission channel** (email + temporary GPT-5.5 key + Jina key).

**3) Verification tools (RefChecker-like + vertical products)**
Boundary: RefChecker is a library; you must supply the reference text yourself or hook up Google search, and it treats "claim splitting" and "evidence localization" as research problems rather than product commitments. On the vertical side (OpenJuris: a case-law database), "citation verification" is proven to work as a selling point, but it depends on a structured authoritative corpus and cannot be transplanted to the open web.

**Market structure conclusion**: demand already sends a clear signal (HN complaints that "citations point to blogspam", requests to "be able to export verified sources"), and supply has three layers — but **no layer delivers all of "per-claim verdict + original-text span + immutable snapshot + offline-verifiable manifest" at once**.

## Q1. Is there room for VeriResearch in general-purpose deep research report generation?

**No chance — if it stays a "report generator". A real chance — if the scoring dimension becomes "verifiability", but that is a different race.**

Reasons (all tied to first-hand data):
1. **Supply is saturated and defined by benchmarks**: gpt-researcher 30,878★, STORM 31,941★, deer-flow 85,731★, dzhng 19,916★, open_deep_research 12,672★ (ungh.cc, 2026-11-24). DRB has already turned "report quality" into a scoreable object with 100 questions / 22 fields + RACE, and LangChain's agent self-reports rank 6 at 0.4344 — a new entrant can only compete on model budget using the same ruler.
2. **Cost is no longer a moat**: GPT Researcher self-reports ~$0.4/run, ~5 minutes; Open DR self-reports $45.98 for a 100-question evaluation on the default configuration. The marginal cost of report generation is close to zero, so differentiation can only come from "work beyond generation".
3. **The pain users complain about is not "not enough generation"**: the HN criticism of Gemini DR is "longer, but cites the same batch of SEO blogspam". That means adding length or adding citations is useless; what works is "does this citation really support this sentence".
4. **A "report" is replaceable; "something you can sign your name to" is not**: OpenAI already ships citations + sources + activity history + three export formats. If VeriResearch delivers the same three-piece set plus a better-looking report, users have no reason to migrate; but PROJECT.md's target users (equity research/consulting/compliance/external publication) are buying "a chain of things you can pull out when questioned".
5. **There is only one defensible position**: change the deliverable from `report.md` to `report.md + claims.verified.jsonl + snapshots/ + manifest.json`, and define the KPIs as "the proportion of claims with V1–V3 evidence" and "the quote match rate". This is exactly the ❓ column for existing products (see table A: the claim-level verification and snapshot rows are empty across the board).

**Conclusion**: do not compete on "report quality" (that is a race of model capability + leaderboard rank); define VeriResearch as "the audit appendage of a report", where the report itself is only a view of the evidence pack. The answer to Q1 depends on the positioning choice, not on technology.

## Q2. Who is already in the "verifiability" race, where are their boundaries, and what is the real gap?

**Existing players (three layers, each with a different boundary)**

- **Traceability UI bundled by the generators**: ChatGPT (citations / sources used / activity history / MD-Word-PDF export), Claude (multi-round progressive search; the docs do not promise verification), Kimi (an RL training-side capability; HLE 26.9% etc. are vendor claims). Boundary: **traceable ≠ verifiable**. They let you open the source, but there is no per-claim verdict; the artifact is bound to the session (OpenAI's docs explicitly say deleting the chat deletes the output), so a third party cannot re-verify the same evidence months later.
- **Academic verification pipelines**: FActScore (atomic facts + Wikipedia), ALCE (citation quality + heavy retrieval infrastructure), RefChecker (triplet three states + evidence localization), DRB FACT (statement-URL support + citation accuracy). Boundary: **they score a system, they do not produce evidence for a single report**; and they all assume "the document set is already given" or "the web page is still there".
- **Vertical verification products**: e.g. OpenJuris (legal case-law database + citation verification, per the author's HN description). Boundary: depends on a structured authoritative source; cannot be transplanted to open-web market/policy/competitor research.

**The real gap (my judgment, based on the uncovered intersection of the three layers)**

1. **The whole chain persisted at once**: claim → verdict → source → **quote span** → **local snapshot copy**, with the snapshot hashed so it can be recomputed offline. No layer provides this (DRB fetches pages but stores no snapshots; RefChecker only localizes to a reference span and keeps no copy of the original text).
2. **Provable separation of the verification process**: existing products cannot prove "writer ≠ verifier" to a third party. VeriResearch's writer/judge separation + independent run folder is the only form that can produce that proof.
3. **Non-semantic checks**: FActScore/ALCE/RefChecker/FACT all make "semantic support" judgments, and none checks number boundaries, units, statistical scope, or published_at recency. This is exactly what PROJECT.md v0.1.2 does (number token boundaries, unit checks, published_at), and among the first-hand material captured there is **no counterpart**.
4. **Post-hoc verification of "reports someone else generated"**: DRB's FACT is the closest public implementation, but it exists as a benchmark submission channel, not a tool you can hand to a client; reports produced by Kimi/GPT Researcher have no general-purpose verifier available.
5. **Deliverable format**: market supply is a report + sources list; what is missing is an "evidence pack" you can hand to compliance or a client (manifest + per-claim verdicts + snapshots + coverage statistics).

**Caveat**: this is a "I did not find it ≠ it does not exist" conclusion. The fetch channels were limited (no GitHub search, no general-purpose search engine), so all it can guarantee is "among the first-hand material we could fetch, none of the vendors above promised these capabilities". This is listed again in the information gaps.

## Q3. How far has academic claim-level attribution got, and why has it not become a consumer tool?

**How far it has got (with sources)**
- **Granularity**: from sentence (SelfCheckGPT-style) → clause/atomic fact (FActScore) → knowledge triplet (RefChecker), with localization of the evidence back to the original span (RefChecker's embedding cosine matching).
- **Judgment**: three states (Entailment/Neutral/Contradiction) + several aggregation rules (strict/soft/major); ALCE splits generation quality into three automatically evaluable dimensions, fluency/correctness/citation quality (the evaluation script exposes `--citations` and `--claims_nli` switches); DRB engineers "is this statement-URL supported" and defines the metrics citation accuracy / effective citations.
- **Reliability calibration**: FActScore's two estimators have Pearson 0.99; DRB self-reports 71.82% agreement between the GPT-5.5 judge and humans, above the 68.78% agreement between humans. In other words, "automatically judging claim support" is academically regarded as **a measurement instrument that can replace human annotation**.

**Why it has not become a consumer tool (every point has a source)**
1. **Different input assumptions**: academic pipelines assume "the corpus is given". FActScore needs a Wikipedia dump (18GB, about 8 hours to build); ALCE needs a self-built 31GB retrieval index, and building it takes an 80GB GPU. The ordinary user's question is "is this true anywhere on the open web", with no pre-built corpus.
2. **Different output**: the output is a score, not evidence. Users want "is this right + where is the evidence + can I still check it tomorrow"; the academic output is "this system scores 73.1". A score cannot be signed; an evidence pack can.
3. **The judge is not auditable**: RefChecker itself lists three hard flaws — triplet extraction is sampling by nature, reverse mapping in localization is unstable, and using an external search agent as a proxy for model memory is "clearly unprincipled". These are research problems, and a product cannot sell "research problems" as an SLA.
4. **No "time" dimension**: evaluation measures "whether the web page supports this right now". Once the page changes it cannot be reproduced. FActScore's answer is to freeze the knowledge source at 2023-04-01, but that only works for Wikipedia; the open web needs snapshots, and no fetch pipeline (including DRB's live fetching with Jina) stores snapshots.
5. **Maintenance curves are disconnected**: pushedAt shows academic repos generally stopped in 2024–2025 (ALCE 2024-10, FActScore 2025-04, RefChecker 2025-05), while the agent side runs through 2026-11 (gpt-researcher 2026-11-23, RAGAS 2026-11-14, deer-flow 2026-11-24). Academic tools lack the iteration cadence and packaging that productization needs (FActScore needs LLaMA-7B weights + a spaCy model; ALCE needs pyserini 0.21).
6. **The buyers of evaluation are not the users**: benchmarks are consumed by researchers and leaderboard submitters (DRB submission needs email + a temporary GPT-5.5 key). Ordinary users are in ChatGPT, not on GitHub.

**In one sentence**: academia has turned "claim-level judgment" into **measurement science**, while a product needs **forensic science**. The gap is not algorithms but "snapshot + artifact + re-verifiability + delivery format". That is exactly VeriResearch's position.

## What VeriResearch can borrow

1. **Use FActScore's claim granularity and RefChecker's three-state verdict**: atomic-fact splitting + `Entailment/Neutral/Contradiction` (corresponding to VeriResearch's supported/ambiguous/refuted, keeping `not_found` as a fourth state), aggregated with the strict rule "any refuted downgrades the claim" — that rule can be written into verification.md as the definition.
2. **Span evidence must be an exact match; do not imitate RefChecker's embedding approximation**: RefChecker uses cosine similarity for localization and admits that "reverse mapping is not trivial". For VeriResearch's quote_match to count as auditable evidence, it has to be a verbatim span + offsets; otherwise downstream cannot re-verify it.
3. **Turn DRB's two FACT metrics directly into product KPIs**: citation accuracy (share of citations that are correctly supported) and effective citations (number of effective citations per claim) — the same kind of definition as PROJECT.md's "quote match rate ≥90%"; they can be emitted as fixed fields in manifest.json and are ready if an external benchmark is ever needed.
4. **Keep the interface grammar OpenAI has already taught users**: report + sources used + activity history + MD/Word/PDF export. Users already know this structure, so VeriResearch's evidence pack should **layer** the claim level and snapshots on top of it rather than replacing the interaction (lower migration cost and less "I don't understand this" resistance).
5. **Borrow RefChecker's Limitations section as a self-disclosure pattern**: always emit "the uncertainty of this verification" in verification.md (e.g. number of not_found, source independence, share of single-source claims, number of failed snapshot fetches). There is precedent, and it prevents heuristics from masquerading as guarantees.

## What not to borrow

1. **STORM's multi-perspective questions → outline → section-by-section generation**: optimized for "writing like an encyclopedia", and officially stated not to produce publication-ready output; the tokens it spends on exploration are orthogonal to the goal of "every claim has an original-text quote". VeriResearch's plan→draft→verify is enough.
2. **GPT Researcher's "crawl many sites and take the most common" as a truth strategy**: that is the heuristic in its disclaimer (vendor claim), not verification; treating "multi-source consensus" as "fact" directly conflicts with "every claim has a quote" (a wrong number reposted 5 times would be judged true).
3. **Report-level LLM-as-judge scoring in the DRB/RACE style as an internal quality gate**: it is a ranking tool "aligned with human labels", cannot point to a specific sentence, and cannot serve as a quality promise to a client; in claim-level verification the LLM is only the second review, while deterministic checks (numbers, quotes, snapshot hashes) are the first.

## Information gaps (wanted to verify but could not fetch)

1. **No GitHub search channel** (neither api.github.com nor github.com was reachable), so repos could only be verified one by one from a list, and **projects/products that appeared in 2026 may be missed**; for deer-flow, dzhng/deep-research, and jina node-DeepResearch only the official description was obtained, and README details were not verified.
2. **Fetching failed for Perplexity / Elicit / scite / Consensus / HuggingFace leaderboards**: whether Perplexity's Deep Research offers citation verification and export, Elicit's evidence panel, and scite's citation statements are all **unverified**; this report makes no feature claims about them.
3. **DRB leaderboard scores** (each product's citation accuracy) were not obtained, so the "industry citation accuracy level" cannot be quantified.
4. **Whether Metaso/Kimi save source snapshots inside the product**: SPA + login required, unverified.
5. **Whether GPT Researcher / STORM save raw web-page snapshots to disk**: the READMEs do not promise it; the source code would have to be read to confirm (if they actually do, the "snapshot" differentiator weakens).
6. **Whether a commercialized "claim-level evidence pack" product exists**: the only indirect evidence is one HN Algolia query ("citation verification" hits 1 at story level), which is not enough to prove absence — this is the biggest judgment risk in this report, and someone with search access should do another round.
