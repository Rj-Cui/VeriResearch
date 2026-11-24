# 从 SuperAgent 迁移说明

- 旧项目：`D:\SuperAgent\superagent-local`（**保持不动**）
- 新项目：`D:\VeriResearch`
- 迁移日期：2026-11-20
- 原则：只借模式，不搬架构；旧项目保留为实验室与参考实现。

## 保留并重新实现的模式

| SuperAgent 中的东西 | 在 VeriResearch 中的位置 | 说明 |
|---|---|---|
| final-check writer/judge 分离 | `scripts/verify.py` + `SKILL.md` | 核查者不能是写作者；按 claim 核查 |
| self-check 确定性检查 | `scripts/checks.py` | 文件存在、非空、格式、长度、路径 |
| 自检三次上限 / 诊断 | `SKILL.md` 硬规则 + 后续 `verify` 状态 | MVP 先实现确定性检查，三次状态机后续补 |
| 每 run 独立目录 + manifest | `scripts/workspace.py` | 时间戳 + slug，子目录固定 |
| Scrapling 本地抓取命令 | `scripts/fetch.py` | `scrapling extract get/fetch`，0 agent turn |
| source ledger | `sources.jsonl` + `snapshots/` | URL、hash、抓取时间、快照路径 |
| 按来源拆并行 | `scripts/fetch.py --max-parallel` | 每个 URL 一个确定性抓取 |
| run 报告 | `outputs/verification.md` | 核查摘要 + claim 表 |

## 明确没有搬过来的东西

| 删掉的东西 | 原因 |
|---|---|
| 17k 行通用编排器 `orchestrator.py` | 维护成本高；宿主原生 subagent 已覆盖大部分 |
| 通用能力图 / DAG 引擎 | 调研产品只需要固定流水线 |
| agent 排行榜 / 加权评分平台 | 对调研产品没有直接价值；保留轻量能力矩阵即可 |
| 134 skill 全库扫描 / 自动采购 | 路由噪声大；改为白名单 + 用户确认安装 |
| 插件目录 / 在线候选 | 与产品无关；插件只是分发壳 |
| `project_patch.py` 代码补丁 | 调研产品不需要 |
| 20+ references | 只保留 source-policy、citation-style 等少量 |
| 跨 4 宿主全量同步 | 先做 Claude Code + Cherry 两个薄壳 |
| 24KB `SKILL.md` | 目标 < 8KB，细节放 recipes/skills |

## 旧项目里可以继续复用的资产

- `D:\SuperAgent\superagent-local\workspace\` 的历史报告与证据，可作为测试样例。
- `D:\SuperAgent\superagent-local\skills\superagent-orchestrator\scripts\agent_adapters.py` 中 `run_local_tool()` 的参数校验思路。
- `D:\SuperAgent\superagent-local\skills\superagent-orchestrator\scripts\self_check.py` 的检查项清单。
- `D:\SuperAgent\superagent-local\AUDIT-2026-11-20-local-tools.md` 里的 Scrapling 排障经验。

## 不要做的事

- 不要修改 `D:\SuperAgent` 下的任何文件；旧项目保持可回滚。
- 不要把 VeriResearch 的核心逻辑再塞回 SuperAgent 的 24KB skill。
- 不要为了跨宿主把 Python 运行时复制多份；宿主壳只做入口，核心只有一份。
