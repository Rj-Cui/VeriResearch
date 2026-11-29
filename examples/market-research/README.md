# Verification example: an AI report with planted errors

`bad-report.md` is a report with **deliberately planted errors**: its body is written from real sources (National Press and Publication Administration / China Writers Association / China News Service), and the errors were inserted by hand. It shows what VeriResearch can catch and what it cannot.

```bash
vr audit --report examples/market-research/bad-report.md
# 或
python scripts/run.py audit --report examples/market-research/bad-report.md
```

## What was planted, what was caught

| Claim | What the report says | The truth | VeriResearch verdict |
|---|---|---|---|
| c1 | 2024 年营收 495.50 亿元，同比 +29.37% `[1]` | exactly matches [1] | `supported` / V2, quote sliced verbatim |
| c2 | 2024 年营收约 440 亿元 `[2]` | matches [2] | `supported` / V2 |
| **c3** | 2024 年营收 **512.8 亿元** `[3]` | none of the three sources has this number | **`not_found`** → "the cited sources do not contain this number (suspected fabrication or wrong marker)" |
| **c4** | 用户规模 6.38 亿人（**没有引用**） | the number is indeed in [1] | `supported`, but flagged "the report does not cite it; a citation should be added" |
| **c5** | IP 改编量 83250 部，标了 `[3]` | the number is actually in `[1]` (s1) | **`not_found` + misattribution: the report marks s3, the number is actually in s1** |
| c6 | IP 改编市场 2985.6 亿元 `[3]` | matches [3] | `supported` / V2 |
| **c7** | 营业收入**同比**下降 29.37% `[1]` | the source says it **grew** 29.37% | **`contradicted`** → "the opposite of what the source says (direction/negation conflict)" |
| c8 | 出海市场超过 50 亿元 `[3]` | matches [3] | `supported` / V2 |

It also reports a separate cross-source conflict group:

```
网络文学营收（2024，差异 11.2%）：495.5（s1）；440（s2）
→ 结论不是「谁对谁错」，而是报告必须并列说明统计口径
```

## Expected output

- Full report: `audit-example.md`
- Conflict list: `conflicts-example.md`
- Machine-readable: see `runs/<id>/outputs/audit.json` after a run
- Per-claim evidence: `runs/<id>/claims/claims.verified.jsonl`
- Snapshots: `runs/<id>/snapshots/s1.md` … (with sha256, re-checkable offline)

The console summary should be:

```
claims 8 / passed 5 / weak 0 / failed 3 / uncited 0 / mismatched 1 / conflicts 1 / same-period groups 0
```

The exit code is `1` (problems found), which can be used directly as a release gate.

## What it does not catch (deliberately left out)

- c9 (the last sentence, 「我们认为未来三年…」) is an inference, not a fact, and is skipped;
- whether the argument is sufficient, whether the source itself is authoritative, whether the statistical scope is correct are **outside** the scope of deterministic verification;
- questions that need semantic judgment (for example 「这句话真的支撑这份结论吗」) require a separate independent LLM review:

  ```bash
  python scripts/llm_verify.py --run runs/<id> --provider command --command '<your-cli>'
  ```
