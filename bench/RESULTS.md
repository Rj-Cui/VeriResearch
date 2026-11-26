# 审计基准结果

- 核心用例：9 个，检查项 39 个，失败 0 个（对照误报见下，按严格 supported 口径另计）
- **注入错误检出率（recall）：100.0%** （11/11）
- **误报率（false alarm）：6.25%** （1/16 个对照未判为 supported）

> 对照计入误报的判据：只有判定为 `supported` 才算通过；`partially_supported`、`stale`、`ambiguous`、`not_found` 均按项目定义计为「正确引用被误判」。

| 用例 | claims | 检出/注入 | 对照 supported | 冲突 | 失败检查 |
|---|---|---|---|---|---|
| market-three-scopes | 8 | 3/3 | 5/5 | 1 | 无 |
| paraphrase-vs-subject-swap | 2 | 1/1 | 1/1 | 0 | 无 |
| direction-and-negation | 3 | 2/2 | 1/1 | 0 | 无 |
| unit-and-period | 3 | 2/2 | 1/1 | 0 | 无 |
| multi-fact-sentence | 2 | 0/0 | 2/2 | 0 | 无 |
| conflict-vs-different-metric | 3 | 0/0 | 3/3 | 1 | 无 |
| uncited-found-and-missing | 2 | 1/1 | 1/1 | 0 | 无 |
| tables-code-and-meta | 3 | 2/2 | 1/1 | 0 | 无 |
| cross-language | 1 | 0/0 | 0/1 | 0 | 无 |

## 已知能力边界（不计入上面的 recall / 误报率）

这些用例是确定性核查**按设计做不好**的场景，用来量化边界而不是粉饰：4/6 达到期望。

| 用例 | 期望 | 实际 | 是否达到 |
|---|---|---|---|
| limit-rounded-number | ['supported'] | partially_supported | **否（已知边界）** |
| limit-superlative | ['partially_supported'] | partially_supported | 是 |
| limit-scope-mismatch | ['partially_supported'] | partially_supported | 是 |
| limit-subject-swap-same-number | ['partially_supported'] | partially_supported | 是 |
| limit-chinese-numeral | ['supported'] | supported | 是 |
| limit-comparative-order | ['contradicted', 'partially_supported'] | supported | **否（已知边界）** |

> 这些缺口需要独立 LLM 语义复核（V3）或人工判定，不能靠阈值调参解决。
