# 语义复核（V3）实测记录：比较级方向写反

本文件记录「确定性核查查不出、但 V3 宿主复核能查出」的一个真实案例。
基准本身是**离线确定性**的（`scripts/bench.py` 跑不了模型），所以这类用例留在
`bench/cases.json` 的 `informational` 段，另外在这里记录 V3 的实测结果。

## 用例

- 来源（快照原文）：`2024年A公司营收120亿元，高于B公司的100亿元。`
- 报告断言：`2024 年 B 公司营收 100 亿元，高于 A 公司的 120 亿元[1]。`

## 结果

| 阶段 | 判定 | 说明 |
|---|---|---|
| 确定性核查（V2） | **supported**（误判） | 两个数字都在引文里、期间/单位一致；`高于/低于` 不在方向词表里，字面层看不出比较对象被调换 |
| 宿主语义复核（V3） | **contradicted** | 复核者指出「来源说 A 高于 B，报告写反了，且 100 高于 120 本身不成立」 |

## 怎么复现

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

实测产物：`runs/20261124-224318-host-v3-demo/`
（`llm-verification/host/pack.md`、`verdicts.jsonl`、`claims/claims.llm-verified.jsonl`、`outputs/audit.md`）。

## 为什么用宿主 agent 而不是 API key

本次运行环境里，模型走的是 DeepSeek Harness 的账号态 provider（`deepseek-account` +
`deepseek-flash`），**没有可直接调用的明文 API key**。所以 V3 的正确形态是
「宿主 agent（或它开的子代理）就是复核者」：

- 用的是用户正在使用的模型与会话额度，不需要额外申请 key；
- 复核者与写作者上下文隔离（子代理拿不到写作推理），满足 writer ≠ judge；
- 换到有 key 的环境，仍可用 `--llm command` / `--llm openai`，判据与合并逻辑完全一致。

## 边界

- 宿主复核是**模型判断**，不是保证：`ambiguous` 仍留给人工；
- 复核只对提交了 verdict 的 claim 生效，缺失的 claim 保留确定性结论并标 `llm_verdict=skipped`；
- 判定比确定性更**宽松**时不会覆盖确定性结论（更严格的判定才生效）。
