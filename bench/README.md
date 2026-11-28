# 审计基准（bench）

一个**离线、可复现**的评测，用来回答两个问题：

- **召回**：我们故意埋进去的错误（编造数字、张冠李戴、方向反转、单位/期间错配、无引用、口径冲突），实际查出多少？
- **误报**：完全正确的引用（对照），被误判多少？

每个用例自带来源与快照，不依赖网络；用例日期相对运行时刻生成，不会像固定日期那样随时间变红。
任何机器跑出来的分数都一样。

```bash
python scripts/bench.py                 # 跑全部
python scripts/bench.py --verbose       # 逐条检查项
python scripts/bench.py --case market-three-scopes
python scripts/bench.py --write bench/RESULTS.md
vr bench                                # 安装后用统一入口
```

退出码：`0` 达到阈值；`1` 低于阈值（默认 recall ≥ 0.9、false alarm ≤ 0.1），可用于 CI。

## 已知边界与 V3

确定性基准跑不了模型，所以「四舍五入」「比较级方向写反」这类用例放在
`informational` 段并如实标为未达到期望。它们的兜底是 **V3 语义复核**：

- 宿主模式（零 API key）：`vr audit --report <文件> --llm host` 生成复核包，
  宿主 agent / 子代理判定后 `--verdicts` 回填；
- 实测记录见 [`RESULTS-semantic.md`](RESULTS-semantic.md)：比较级写反用例
  确定性判 `supported`，宿主 V3 判 `contradicted`。

## 当前结果

见 [`RESULTS.md`](RESULTS.md)（由 `--write` 生成）。摘要：

| 指标 | 数值 |
|---|---|
| 核心用例 | 9 个 / 39 项检查 |
| 注入错误检出率 | 11/11（100%） |
| 误报率 | 1/16（6.25%） |
| 已知能力边界 | 4/6 达到期望 |

对照只有判定为 `supported` 才算通过：`partially_supported` / `stale` / `ambiguous` /
`not_found` 均按项目定义计入误报（跨语言 1 条即属此类，是已登记的确定性缺口）。
`cases.json` 顶层的 `meta` 把上述分母冻结成账本，`scripts/bench.py` 会重新测量并比对，
不一致即非零退出（改标签/删用例不能悄悄挪动分母）。

**必须说清楚的三件事**：

1. **这是自己出的卷子**。用例由项目作者编写，样本量小（15 个用例），只能证明“实现没有明显退化”，
   **不能**代表外部真实报告的检出率。
2. **已知边界是故意放进去的**。四舍五入的引用、比较级方向写反目前仍查不出/只给降级告警，
   用 `informational` 用例计量并明示，而不是把它们从基准里删掉。
3. **阈值是下限**。调参不能解决语义问题；那需要独立 LLM 复核（V3，`vr audit --llm auto`）。
   v0.3 的目标是用 20–50 份真实外部报告（Kimi / GPT Researcher / 人写）扩充本基准。

## 用例格式

`cases.json` 里每个用例：

```json
{
  "id": "unique-id",
  "title": "人读标题",
  "informational": false,          // true = 已知边界用例，只记录不计入 recall/误报
  "sources": {
    "s1": {"url": "https://...", "title": "...", "text": "快照正文（逐字）"}
  },
  "report": "# Markdown 报告正文（含 [1] 引用与参考列表）",
  "expect": [
    {"contains": "495.50", "verdict": "supported", "why": "control"},
    {"contains": "512.8", "verdict": "not_found", "why": "fabricated"}
  ],
  "expect_flags": [
    {"contains": "6.38", "flag": "auto_matched"}
  ],
  "expect_absent": ["只应出现在代码块里的数字"],
  "expect_conflicts": 1,
  "expect_claim_count_min": 2,
  "expect_claim_count_max": 4
}
```

- `expect.verdict` 可以是字符串或候选列表（多个可接受结果）。
- 期望 `supported` 的条目算**对照**（进入误报率分母）；其余算**注入错误**（进入召回分母）。
- 对照只有在实际判定为 `supported` 时才通过；`partially_supported` 等弱判定按误报计
  （候选列表只表示用例层面可容忍，不改变误报口径）。
- 顶层 `meta` 是冻结的计数账本（核心/边界用例数、检查项、三个分母）；`scripts/bench.py`
  每次实算后与它比对，不一致 → 非零退出。改期望/增删用例必须同步改 `meta`。
- `expect_flags` 检查 `audit` 元数据里的 `uncited` / `auto_matched` / `citation_mismatch`。
- `expect_conflicts` 检查高置信冲突组数量。
- `informational: true` 的用例只出现在「已知能力边界」表里，不参与阈值判定。

## 加用例

1. 复制一个现有用例，改 `id` / `sources` / `report`。
2. 快照文本要**逐字**包含你想让引擎引用的句子（审计会从快照切片当引文）。
3. 报告里的链接必须与 `sources.*.url` 完全一致（离线模式不抓取）。
4. 跑 `python scripts/bench.py --case <id> --verbose` 看实际判定，再决定期望值。
5. **不要为了让基准变绿而放宽期望**。如果实现做不到，把用例标成 `informational` 并在
   `docs/AUDIT-2026-11.md` 的「已知边界」里登记。
