# 借鉴与不借鉴

这份文档记录 VeriResearch 参考了哪些同类项目、借了什么、为什么没有照搬。
原则：借机制，不借复杂度；能确定性完成的事情不交给模型。

## 1. 检索与抓取

| 来源 | 借鉴 | 没有照搬 |
|---|---|---|
| GPT Researcher | 并行抓取、来源聚合、报告引用结构 | 为每个小步骤开 agent 的堆叠；无 claim 级核查 |
| Open Deep Research | breadth/depth 预算、并发上限、上下文压缩 | 框架依赖、云 API 绑定 |
| STORM | 多视角提问、先大纲后写作、来源绑定 | 百科式长文；弱事实核查 |
| Firecrawl / Crawl4AI | JS 渲染、Markdown 抓取、并发抓取的产品化思路 | 作为默认依赖；默认仍用 Scrapling |
| Trafilatura / Readability | 正文抽取、去导航/样板 | 未强制安装；当前用内置 HTML 解析 |
| Scrapling | 本地确定性抓取、stealth fetch | 不把抓取交给 agent |

VeriResearch 的默认策略：**本地 Scrapling 并行抓取（0 agent turn）**，按域名限流、失败重试、内容 hash 去重。只有本地抓不到（登录、GUI、特殊 JS）才用 agent fetch。

## 2. 编排与状态

| 来源 | 借鉴 | 没有照搬 |
|---|---|---|
| LangGraph | 显式状态、checkpoint/resume、human-in-the-loop | 引入框架依赖；VeriResearch 用固定研究流水线 |
| OpenAI Agents SDK | tracing、guardrails、结构化输出 | 供应商锁定；verifier 可用任意 CLI/API |
| Anthropic Claude Code | skill 渐进披露、subagent、plugin 作为分发 | 与宿主原生能力竞争；VeriResearch 只做薄壳 |
| Google ADK / A2A | 跨 agent 互操作、协议标准化 | 自造 agent 通信协议；当前只做本地 CLI |
| MCP | 工具接口标准化 | 把 MCP 当编排层 |

## 3. 核查与证据

| 来源 | 借鉴 | 没有照搬 |
|---|---|---|
| FActScore / RAGAS / AttrScore | claim 分解、groundedness、citation precision/recall | 只用文本相似度；VeriResearch 用快照+引文+判定 |
| Elicit / Consensus / NotebookLM | claim 表格、点击到原文、source-grounded UX | 封闭云、不可导出；VeriResearch 输出本地证据包 |
| 合规审计实践 | 数据 lineage、可复现、不可篡改日志 | 只交报告、不交证据包 |

## 4. 明确不借的东西

- 通用多 agent 编排平台（LangGraph/CrewAI/宿主原生的战场）。
- agent 排行榜/通用评分平台（过期快、和任务不匹配）。
- 静默下载/执行未知 agent/插件（供应链风险）。
- 24KB SKILL.md + 17k 行编排器（维护重量，不是产品重量）。
- 多 agent 万能化（只在并行取源、独立核查两处用）。
- 免费额度套利/CLI 怪癖（脆弱，且有 ToS 风险）。
- 把 URL 当证据（必须有快照 + 引文）。
- 无 provenance/过期机制的知识库。

## 5. 当前已落地的借鉴

- 并行抓取 worker + 按域名限流 + 重试 + 内容 hash 去重（GPT Researcher / Open Deep Research 思路）。
- 任务级 fan-out：一个网站/子任务一个 agent，互不依赖的任务并行（planner → parallel workers 思路）。
- 固定研究流水线 + claim ledger（不引入 LangGraph 依赖）。
- 独立 LLM verifier，只读 claim + snapshot（FActScore/RAGAS 的 claim 级思路）。
- 薄宿主壳（Claude Code plugin / Cherry skill），不复制运行时。
- 本地优先、确定性优先、证据包优先。
