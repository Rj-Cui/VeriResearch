# PROJECT: VeriResearch / 可验证调研

> 定位决策见 `docs/STRATEGY.md`；技术审计见 `docs/AUDIT-2026-11.md`。

## 一句话

**给已经写好的研究报告做可核查性审计**：把「这份报告里哪些话站不住」变成一份可以逐条点开到原文快照的清单，以及一个第三方可以离线复验的证据包。

## 问题

- AI 写的报告里，引用可能是事后补的，URL 可能从没抓过，数字可能跨口径拼接。
- 现有 deep research 产品擅长生成，不擅长证明；用户抽查 30 个链接没有时间。
- 被客户/上级/审计追问「这个数字哪来的」时，拿不出东西。
- 现有核查工具要么是给系统打分的 benchmark（输出分数不是证据），要么依赖结构化权威库（无法平移到开放 web）。

## 产品

**主入口：`vr audit report.md`** —— 输入一份报告 + 它的链接/参考列表，输出：

```
runs/<ts>-audit-<slug>/
  outputs/audit.md            # 人读：按风险排序的问题清单 + 建议动作
  outputs/audit.json          # 机读：结构化结论
  outputs/conflicts.md/json   # 跨来源口径冲突
  outputs/verification.md     # 确定性核查明细
  claims/claims.verified.jsonl# 逐条 claim + verdict + 引文 + 证据级别
  snapshots/                  # 运行时快照（带 sha256，离线可复验）
  sources.jsonl / manifest.json
```

五个可核查结论：

1. 有数字的断言**有没有引用**；
2. 引用是否**张冠李戴**（数字在别的来源里）；
3. **数字在不在**所引来源里（编造/串行）；
4. **方向与口径是否一致**（源说下降，报告写增长）；
5. 多来源是否**互相矛盾**（同单位同期间同指标，数值不同）。

**辅助入口：`vr run --query/--urls --claims`** —— 从零生成一份带证据的报告骨架，用于自己的调研流程，不是主战场。

## 目标用户

主目标（唯一优先）：**用 AI 写研究报告、但必须为报告内容签字的团队**。

- 行研 / 咨询分析师：初稿 AI 写，交付前要能回答「这个数字哪来的」。
- 投资 / 尽调研究员：多份研报交叉比对，需要说清口径差异。
- 内容主编 / 运营负责人：发布前门禁，`vr audit` 非零退出即拦下。
- 合规 / 风控审阅：需要可离线复验的证据包，而不是又一个链接。

交付形态是 **agent-first**：用户在 Claude Code / Cherry Studio / DeepSeek Harness 里说「用 VeriResearch 核查这份报告」，agent 调 `vr audit` 并逐条汇报。CLI 是引擎，不是界面。

次目标：AI 研究产品的开发者（把 VeriResearch 当证据层 / 引用准确率基线）。

明确不服务：要「一键生成研究报告」的人（用 Kimi / GPT Researcher / OpenAI Deep Research）；要「学术文献综述」的人（用 Elicit / Consensus）；要做「通用多 agent 编排 / agent 排行榜」的人。

## 范围

- 已有报告的事实核查（AI 生成或人写）。
- 市场 / 竞品 / 政策 / 尽调报告的证据链构建。
- 跨来源口径冲突检测。
- 领域知识库与来源策略的复用。

## 非目标

- 通用多 agent 编排平台。
- agent 排行榜 / 通用评分平台。
- SaaS、账号体系、云端存储。
- 自动改写正文（只给动作清单，不替人下笔）。
- 替代人的最终判断。

## 核心指标

| 指标 | 目标 | 实测（2026-11，`bench/`） |
|---|---|---|
| 注入错误检出率 | ≥ 90% | 11/11（100%，作者自编 9 用例） |
| 误报率 | ≤ 10% | 1/16（6.25%） |
| 已知能力边界 | 明示不粉饰 | 4/6 达到期望（2 个仍需 LLM） |
| 每条 claim 有 V1–V3 证据 | 100% | verification.json |
| 引文匹配率 | ≥ 90% | quote_match=exact 占比（audit 生成的引文天然 exact） |
| `not_found` 在正文事实部分 | 0 | report.md「未通过核查」为空 |
| 单份报告耗时 | ≤ 3 分钟（不含网络） | 3–5 秒（3 源 8 断言） |
| 默认模型调用 | 0 次 | 0 次 |

## 架构

```
# 核查（主）
report.md + links
  -> parse blocks/sentences -> resolve references
  -> fetch snapshots (deterministic, hash)
  -> numeric anchors -> quote localization (verbatim slice of snapshot)
  -> claim ledger (auto) -> deterministic verify -> conflicts
  -> audit.md + evidence pack

# 研究（辅）
brief -> plan -> discover -> fetch -> extract claims(host agent) -> draft
      -> independent verify -> repair -> evidence pack
```

- 多 agent 只用于：并行取源、独立核查。
- 抓取走本地 Scrapling / urllib，0 agent turn。
- 核查按 claim 批，不按报告章节。
- 知识库按需检索，不整库注入。

## 与 SuperAgent 的关系

`D:\SuperAgent\superagent-local` 保留为实验室与参考实现。VeriResearch 只借鉴其 writer/judge 分离、自检、run folder、Scrapling 抓取和 source ledger 模式；不搬通用编排器。

## 路线图

1. v0.1（已完成）：CLI + claim schema + 并行抓取 + fan-out + 快照 + 确定性核查 + 独立 LLM 核查 + 报告骨架 + 宿主包。
2. v0.1.2（已完成）：证据链硬化（快照路径 containment、hash 重算、数字边界、published_at、ambiguous、SSRF、quote_match、来源独立性、并发核查、修复计划）。
3. **v0.2（已完成，定位切换）**：`audit` 主入口（报告 → claim ledger → 证据包）；跨来源口径冲突检测；核查硬化（方向/否定一致性、文本重合度、hash 与状态诚实性、unsafe 口径）；可移植性（路径解析、打包、`vr` 命令）；定位与审计文档。
4. **v0.2.1（已完成）**：公开基准 `bench/`（9 核心 + 5 已知边界用例，离线可复现）；hash 根写入 manifest + ledger 篡改检测；重复内容不冒充独立佐证；`parse_date` 月份修正；self-check 接线；`llm_verify` 摘录口径统一与陈旧判定告警。
5. **v0.3（计划）**：用 20–50 份外部真实报告扩充 benchmark；LLM 语义复核接线（V3 默认路径）；PDF/docx 输入；`repair` 生成改写候选并重跑。
7. v0.4：团队模式（多报告批量核查、来源库复用、复核流转记录）。
8. v1.0：两个宿主验证 + 3 个真实任务基准 + 公开 citation accuracy 指标。
