# Semantic review (V3) field record: a reversed comparative

This file records one real case that "deterministic checking cannot catch, but host V3 review can".
The benchmark itself is **offline and deterministic** (`scripts/bench.py` cannot run a model), so cases of this kind stay in the
`informational` section of `bench/cases.json`, and the V3 results are recorded here separately.

## Case

- Source (verbatim snapshot): `2024年A公司营收120亿元，高于B公司的100亿元。`
- Report assertion: `2024 年 B 公司营收 100 亿元，高于 A 公司的 120 亿元[1]。`

## Results

| Stage | Verdict | Notes |
|---|---|---|
| Deterministic check (V2) | **supported** (misjudged) | Both numbers are in the quote and the period/unit agree; `高于/低于` ("higher/lower") is not in the direction vocabulary, so the swapped comparison is invisible at the literal layer |
| Host semantic review (V3) | **contradicted** | The reviewer pointed out that the source says A is higher than B while the report reverses it, and that 100 being higher than 120 does not hold in the first place |

## How to reproduce

```bash
# 1. 生成确定性结果 + 宿主复核包（不需要 API key、不联网）
vr audit --report report.md --run runs/<id> --no-fetch --llm host

# 2. 宿主 agent（或子代理）读 llm-verification/host/pack.md，
#    按契约把判定写进 llm-verification/host/verdicts.jsonl
#    本仓库的实测由一次子代理完成，模型就是当前会话正在使用的模型

# 3. 回填并重渲染
vr audit --report report.md --run runs/<id> --no-fetch --llm host \
  --verdicts runs/<id>/llm-verification/host/verdicts.jsonl
# 或
vr verify-host --run runs/<id> --verdicts <file>
```

Artifacts from the measured run: `runs/20261124-224318-host-v3-demo/`
(`llm-verification/host/pack.md`, `verdicts.jsonl`, `claims/claims.llm-verified.jsonl`, `outputs/audit.md`).

## Why a host agent instead of an API key

In this run environment the model was reached through DeepSeek Harness's account-state provider (`deepseek-account` +
`deepseek-flash`), with **no plaintext API key available for direct calls**. The correct shape of V3 is therefore
"the host agent (or a subagent it spawns) is the reviewer":

- it uses the model and session quota the user is already on, so no extra key has to be requested;
- the reviewer's context is isolated from the writer's (a subagent cannot see the writing reasoning), which satisfies writer ≠ judge;
- on an environment that has a key, `--llm command` / `--llm openai` still work, with exactly the same criteria and merge logic.

## Boundaries

- Host review is **model judgment**, not a guarantee: `ambiguous` is still left to humans;
- review applies only to claims that submitted a verdict; missing claims keep the deterministic conclusion and are marked `llm_verdict=skipped`;
- a verdict **looser** than the deterministic one does not override it (only stricter verdicts take effect).
