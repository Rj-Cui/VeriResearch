# Recipe: verify an existing report (main flow)

This is VeriResearch's main flow. The user already has a report in hand (AI-written or human-written) and needs to know
**which sentences do not hold up**, while leaving behind re-verifiable evidence.

## Input

- Report file: `.md` / `.txt` / `.html` (convert PDF to text yourself for now; support lands in v0.3).
- Links and reference lists inside the report (`[1] ... https://...` / `## 参考来源` / inline Markdown links).
- Optional: `--urls` to supply an extra source list; `--run` to reuse snapshots that were already fetched (offline verification).

## One command

```bash
vr audit --report report.md
# 或：python scripts/run.py audit --report report.md
# 离线复用已有快照：--run runs/<id> --no-fetch
# 报告里没有链接时：--urls urls.txt
# 核查 VeriResearch 自己的报告（[cN] 标记）：--ledger runs/<id>/claims/claims.jsonl
```

It does seven things, all deterministic, with zero model calls:

1. **Parse** the report into blocks and sentences (skipping code blocks and the reference-sources section), keeping exact offsets.
2. **Parse citations**: numbered `[1]` citations, reference lists, inline links, bare URLs, `[cN]` ledger markers.
3. **Fetch snapshots** and record a sha256 for each source; if a fetch fails, record the failure honestly instead of substituting an error page.
4. **Locate number anchors**: amounts/counts/percentages in the assertion serve as strong anchors, years as weak anchors.
5. **Slice quotes verbatim**: a quote is `snapshot[start:end]`, taken word for word from the snapshot — no transcription drift.
6. **Build the claim ledger + run deterministic checks**: number/unit/period/direction/text overlap/hash.
7. **Detect cross-source conflicts**: same unit, same period, same metric name, different values → conflict list.

## Humans/models only handle what remains

Deterministic checking only judges "literal text, numbers, direction, provenance". The following need an independent LLM (`scripts/llm_verify.py`)
or a human:

- qualitative assertions (sentences without numbers);
- whether the argument is sufficient, the sampling sound, the scope definition correct;
- whether the quote really supports this inference (deterministic checks can only prove "the literal text is there" and "the direction agrees").

## Acceptance

- Every assertion containing a number has a source, or is explicitly marked "uncited".
- Every claim either has a snapshot + quote, or is `not_found`.
- Misattributed citations are pointed out, together with "which source it should be".
- Conflicting sources are shown side by side; never averaged, never silently resolved to one.
- The original report is never silently rewritten; all changes are given as an action list.

## Output

```
runs/<run-id>/
  outputs/audit.md            # 人读：风险排序 + 建议动作
  outputs/audit.json          # 机读
  outputs/conflicts.md/json   # 口径冲突
  outputs/verification.md     # 确定性明细
  claims/claims.verified.jsonl
  snapshots/                  # 带 hash 的快照
  sources.jsonl / manifest.json
```

## Exit codes (usable as a release gate)

- `0`: no problems found (still does not mean the argument is sufficient).
- `1`: uncited numbers / misattribution / fabricated numbers / scope conflicts found.
- `2`: unable to verify (no sources, report missing, etc.).

## Pitfalls

- With no links in the report there is no evidence to check: ask for a source list first; do not make one up.
- Citation numbers may point to the wrong source: `audit` reports misattribution, but whatever slips through still needs an LLM/human.
- The same number may be reposted by several outlets: identical-content snapshots are recognized and cannot count as independent corroboration.
- A snapshot is evidence "as of the verification time"; later changes to the page do not affect this conclusion, but the snapshot cannot be treated as the current state either.
- Quotes joined with the Chinese ellipsis "……" match less reliably; split them into two claims when necessary.
