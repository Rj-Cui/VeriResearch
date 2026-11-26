# VeriResearch / 可验证调研

> 不是「再多写一份带引用的报告」，而是回答一个更硬的问题：**这份报告里哪些话站不住？**
> 每一条事实要么能点开到一个**运行时快照**里的一段**原文**，要么被明确标为「没找到依据」。

VeriResearch 是一个本地优先的**报告核查器**：输入一份已经写好的报告（AI 写的或人写的）+ 它的链接，输出逐条证据、问题清单、口径冲突和可离线复验的证据包。它不试图做通用多 agent 编排平台，也**不**以「生成研究报告」为主业。

- 定位决策：[`docs/STRATEGY.md`](docs/STRATEGY.md)
- 技术审计（哪些承诺以前是假的、已修了什么）：[`docs/AUDIT-2026-11.md`](docs/AUDIT-2026-11.md)
- 同类项目一手对比：[`research/competitor-scan-2026-11.md`](research/competitor-scan-2026-11.md)

## 它解决什么问题

AI 写的报告里，最常见的问题不是「写得不好」，而是：

1. **有数字、没引用**；
2. **引用张冠李戴**——数字在 A 来源里，报告标了 B；
3. **数字根本不在所引来源里**（编造或串行）；
4. **方向反了**——来源说下降，报告写增长；
5. **口径冲突**——同一个指标，三个来源三个数，报告悄悄取了一个。

这些用 eyeball 抽查 30 个链接是查不完的。VeriResearch 把它们自动化，并留下证据。

一次真实核查（`examples/market-research/bad-report.md`，3 个真实来源，8 条断言，5 秒内完成）：

```
事实性断句：8 条        报告自带引用：88%
通过核查：5/8           未通过：3（2 not_found + 1 contradicted）
─────────────────────────────────────────────────────────────
c3  2024 年营收规模为 512.8 亿元 [3]        not_found
    → 所引来源中找不到该数字（疑似编造或串号）
c4  截至 2024 年底，用户规模达 6.38 亿人     supported
    → 报告没有引用，但已在来源 s1 中找到支撑（建议补引用）
c5  IP 改编量 83250 部（种）[3]              not_found
    → 引用张冠李戴：报告标 s3，数字实际在 s1
c7  营业收入同比下降 29.37% [1]              contradicted
    → 与来源说法相反（来源写的是增长 29.37%）
跨来源口径冲突（1 组）
    → 网络文学营收（2024，差异 11.2%）：495.5（s1）；440（s2）
    → 结论不是「谁对谁错」，而是报告必须并列说明口径
```

完整输出见 [`examples/market-research/audit-example.md`](examples/market-research/audit-example.md)。

## 适合谁 / 不适合谁

**适合**（详见 [`docs/STRATEGY.md`](docs/STRATEGY.md)）：

- 行研 / 咨询分析师：AI 出初稿，交付前要能回答「这个数字哪来的」。
- 投资 / 尽调研究员：多份研报交叉比对，要能说清口径差异。
- 内容主编 / 运营：发布前门禁，`vr audit` 非零退出即拦下。
- 合规 / 风控审阅：需要可离线复验的证据包，不是又一个链接。
- AI 研究产品开发者：需要一个「引用是否站得住」的本地基线。

**不适合**：

- 想一键生成研究报告的人 → 用 Kimi / GPT Researcher / OpenAI Deep Research，它们在生成上强得多。
- 想找学术文献的人 → 用 Elicit / Consensus。
- 想找通用 agent 编排平台 / 排行榜的人 → 这是别人的战场。

## 快速开始

```bash
# 0. 安装（核心零依赖；Python ≥ 3.10）
pip install -e .          # 装出 vr 命令
# 或：pip install -e ".[doc]"  # 额外支持 CJK/扫描版 PDF（pypdf）
# 或者不安装，直接用脚本：
python scripts/run.py audit --report report.md

# 1. 核查一份报告（它会自动抓取报告里的链接）
vr audit --report report.md

# 2. 看结果
cat runs/<run-id>/outputs/audit.md
```

支持的输入：`.md` / `.txt` / `.html` / `.docx` / `.pdf`（docx 用标准库解析；PDF 在缺少
解析库或遇到 CJK/CID 编码、扫描件时会明确报错并给建议，不会读出一堆乱码）。

离线复用已抓好的快照：

```bash
vr audit --report report.md --run runs/<id> --no-fetch
```

报告里没有链接时，先给来源清单：

```bash
vr audit --report report.md --urls urls.txt
```

`urls.txt` 每行 `标题<TAB>URL` 或只有 URL。

### 语义复核（V3）：用「你正在用的模型」，不需要 API key

确定性核查只判「字面、数值、方向、口径词、出处」。**四舍五入、口径措辞、夸大表述、比较级方向写反**
这类问题只有模型能判。默认 `--llm auto`：配置了外部复核模型就用它，没配置就**自动生成一份宿主复核包**
（不假装跑过，也不静默跳过）。

**宿主模式（推荐，零 key）**：让宿主 agent / 子代理当复核者，它用的就是你当前会话的模型。

```bash
# 1) 生成确定性结论 + 复核包
vr audit --report report.md --llm host
#    -> runs/<id>/llm-verification/host/pack.md
#       runs/<id>/llm-verification/host/verdicts.jsonl   （空模板，逐行写 JSON）

# 2) 宿主 agent（或它开的子代理）读 pack.md，按契约写 verdicts.jsonl
#    长报告可以拆给多个子代理（例如每个 10 条），各自产出一个 verdicts 文件

# 3) 回填并重渲染
vr verify-host --run <id> --verdicts runs/<id>/llm-verification/host/verdicts.jsonl
# 或：vr audit --report report.md --run <id> --no-fetch --llm host --verdicts <file>
```

- 复核包默认列出**全部事实 claim**（确定性层无法知道哪条 supported 其实是错的，
  例如把「A 高于 B」写反）；`--only-unsafe` 只收不确定项，省 token 但会漏。
- `claim_id` 必须对得上；判定比确定性更**严格**才生效，更宽松的会被忽略并记录原因。
- **每条 verdict 必须带 `claim_sha256`**（在 `pack.md` 对应 claim 的指纹行里，`jobs.json`
  也有）：它把判定绑定到"这一版 claim 文本 + 引文 + 来源"。缺指纹、指纹不匹配、或 claim
  不在包里（跨 run / 旧包 / `--only-unsafe` 之外的 claim）都会被拒绝。
- **坏行整体拒绝**：`verdicts.jsonl` 里只要有一行 JSON 坏 / verdict 非法 / claim_id 未知 /
  重复 claim_id，整份文件不会被应用（退出码非零，不改任何 ledger）；确实要部分应用时加
  `--allow-partial`（`merge_host_verdicts(..., allow_partial=True)`）。
- 缺失的 claim 保留确定性结论并标 `llm_verdict=skipped`（不覆盖原来的 `checked_by`）。
- **多子代理逐个回填会累积**：先合并 A 的判定，再合并 B 时 A 的判定保留（以
  `claims.llm-verified.jsonl` 为基线），不会互相覆盖。
- 子代理与写作者上下文隔离，满足 writer ≠ judge。
- 快照哈希/锚定在回填时失效 → 该条不授予 V3，证据级降 V1 并提示 `re-run verify`。

**外部模式（有 key/CLI 时）**：

```bash
vr audit --report report.md --llm command --llm-command 'your-cli'   # prompt 走 stdin
vr audit --report report.md --llm openai                             # 需 OPENAI_API_KEY
```

实测：比较级方向写反（「B 高于 A」vs 来源「A 高于 B」）确定性判 supported，
**宿主 V3 复核判 contradicted**，证据在 `runs/20261124-224318-host-v3-demo/` 与
[`bench/RESULTS-semantic.md`](bench/RESULTS-semantic.md)。

### 修复闭环

```bash
python scripts/repair.py --run <id> --json            # 每条问题 claim 的改写候选
python scripts/repair.py --run <id> --apply safest    # 应用安全候选并自动重跑核查
```

`--apply` 只写 `claims/claims.repaired.jsonl`，**不会覆盖**你的原始 ledger，也不会自动改写
报告正文；应用后如果某条判定变差会自动回滚该条。

### 真实报告基准（dev split）

```bash
vr bench-real --cases-dir bench/real/cases --labels gold          # 表格
vr bench-real --cases-dir bench/real/cases --labels gold --json   # 机器可读
```

- 6 份真实写法报告 × 35 条双人标注（κ=0.797），引用真实网页快照，离线可跑。
- 首跑：`unsafe_recall 0.778 (7/9)`、`false_alarm 0.154 (4/26)`、冲突 6/6、数字类检出 3/3；
  期间类 1/3、无数值陈述误报 2/6 —— **这是 dev split，不能当公开准确率**。
- 规范/限制/已知缺口：[`bench/real/spec.md`](bench/real/spec.md)｜结果与复现：[`bench/real/RESULTS.md`](bench/real/RESULTS.md)。

### 发布门禁（`vr gate`，CI/宿主）

```bash
vr gate --run <run> --profile research                       # 绝对阈值
vr gate --run <run> --baseline .github/audit-baseline.json   # 增量：只拦新增/变差
vr gate --run <run> --mode host                              # 宿主用：一行 JSON
```

- 退出码：0 可发布 / 1 阻止 / 2 无法评估（数据缺失不会静默放行）。
- profile：`research`（未证实 ≤30%）、`due-diligence`（≤15%）、`compliance`（=0，冲突/未引用/V1 都拦）。
- **增量基线**是能进 CI 的关键：历史遗留问题只告警，PR 只对"新增问题/回归"红灯。
- 模板：[`docs/CI-GATE.md`](docs/CI-GATE.md) · [`examples/ci/audit-gate.yml`](examples/ci/audit-gate.yml)
  · [`.github/actions/audit-gate/action.yml`](.github/actions/audit-gate/action.yml) · [`.pre-commit-hooks.yaml`](.pre-commit-hooks.yaml)。

### 证据包：导出 / 离线验包 / 包外锚

```bash
vr evidence root   --run <id>                     # 证据根 pack_root
vr evidence export --run <id> --out pack.zip      # 确定性 zip（同一 run 两次导出字节一致）
vr evidence verify pack.zip                       # 离线验包：0=通过 1=不一致 2=无法验证
vr evidence verify pack.zip --expect-root sha256:…   # 用包外锚校验
vr evidence anchor pack.zip                       # 打印一行可粘贴的锚（写进 git commit/工单/邮件）
```

- 验证链：快照实际哈希 vs ledger `content_hash` → `sources_sha256` vs manifest → manifest 锚 vs ledger →
  包根哈希 → zip 内 `PACK.json` 逐文件 sha256。任何一项不一致即 rc=1。
- **包外锚**：把 `pack_root`（或 `zip_sha256`）记录到**包外**，就能识破"快照 + ledger + manifest
  一起自洽重写"的整包伪造——实测：只验包内 rc=0，带 `--expect-root` rc=1（anchor-mismatch）。
- 规范与威胁模型：[`docs/evidence-pack-v1.md`](docs/evidence-pack-v1.md)。

### 核查 VeriResearch 自己生成的报告

VeriResearch 的报告用 `[cN]` 标记引用 claim。核查它时用 `--ledger` 把 `[cN]` 映射回来源：

```bash
vr audit --report runs/<id>/outputs/report.md \
  --run runs/<id> --no-fetch \
  --ledger runs/<id>/claims/claims.jsonl
```

> 研究模式的 run 自带 `outputs/report.md` 和它的 `claims.verified.jsonl` / `verification.*`。
> 直接 `--run` 复跑会覆写这些证据文件，所以默认会被拒绝（退出码 2）；先复制一份 run，
> 或确实要就地重查时显式加 `--in-place`。

### 从零做一份带证据的调研（辅助入口）

```bash
vr init --slug market-research
vr discover --run runs/<id> --query "中国网络文学 市场 2025"   # 或用 --manual urls.txt
vr fetch --run runs/<id> --urls urls.txt
vr verify --run runs/<id> --claims claims.jsonl
vr report --run runs/<id> --title "市场调研"
```

一条命令跑前四步：

```bash
vr run --slug demo --urls urls.txt --claims claims.jsonl --title "Demo"
```

**注意**：在这条路径上 claim ledger 需要由宿主 agent（或人）**逐字**从快照里摘引文。
主流程 `vr audit` 不需要这么做 —— 它自己从快照里切引文。

## 它到底检查什么

| 结论 | 判定 | 确定性 | 说明 |
|---|---|---|---|
| 有没有引用 | `audit.uncited` | ✅ | 有单位数字的句子没标来源 |
| 引用是否张冠李戴 | `audit.citation_mismatch` | ✅ | 数字不在所引快照里，但在另一个来源里 → 给出应改的来源 |
| 数字在不在源里 | `not_found` | ✅ | 引文无法定位到快照中的数字锚点 |
| 方向是否一致 | `contradicted` | ✅ | 增长/下降、否定词与来源相反 |
| 口径是否冲突 | `outputs/conflicts.md` | ✅ | 同单位 + 同期间 + 同名指标 + 不同数值 + 不同来源 |
| 统计口径词 | `partially_supported` + note | ✅ | 来源限定「规模以上 / 重点平台 / 上市公司」，断言却没写 |
| 四舍五入的引用 | `partially_supported` + note | ✅ 近似告警 | `12.35` 写成 `约 12.4` → 找出最近数字并标注差异，不当作精确支持 |
| 引文是否逐字 | `quote_match` = `exact`/`fuzzy`/`none` | ✅ | 引文由程序从快照切片，`exact` 是构造结果；`fuzzy`（≥0.9 但不是连续子串）只算证据不足，**不判 supported** |
| 快照是否被改过 | `snapshot_hash_verified` | ✅ | sha256 重算 |
| 语义是否真的支持 | `evidence_level` = V3 | ❌ 需 LLM | 独立 LLM 复核，读不到报告与作者推理 |

证据级别：

- **V1**：快照存在（路径 containment + hash 重算）且引文匹配；
- **V2**：V1 + 值/期间/单位/数字 + 方向一致 + 文本重合；
- **V3**：V2 + 独立 LLM 判定 supported + hash 校验通过；
- **V4**（规划）：高风险 claim 需要第二个独立来源或显式冲突记录。

## 基准：它到底有多准

不是"我们觉得准"，是**离线可复现的实测**：

```bash
python scripts/bench.py          # 或：vr bench
```

| 指标 | 实测 | 说明 |
|---|---|---|
| 注入错误检出率 | **11/11（100%）** | 编造数字 / 张冠李戴 / 方向反转 / 单位期间错配 / 无引用 / 口径冲突 |
| 误报率 | **1/16（6.25%）** | 16 个正确引用对照中 15 个判为 supported；跨语言 1 条降级为 partially_supported，按定义计入误报 |
| 已知能力边界 | 4/6 达到期望 | 剩下 2 个（四舍五入、比较级方向）由 V3 语义复核兜底，见 [`bench/RESULTS-semantic.md`](bench/RESULTS-semantic.md) |

**必须说清楚**：核心用例由项目作者编写、只有 9 个，只能证明「实现没有明显退化」，
**不代表外部真实报告的检出率**；已知边界用例（`informational`）故意保留在基准里计量，
而不是从分母里删掉。完整结果见 [`bench/RESULTS.md`](bench/RESULTS.md)，
边界清单见 [`docs/AUDIT-2026-11.md`](docs/AUDIT-2026-11.md) 第 9–10 节。

## 输出结构

```
runs/<timestamp>-<slug>/
  manifest.json              # 状态、计数、实际输出根目录
  sources.jsonl              # source_id/url/final_url/status/hash/published_at
  snapshots/                 # 运行时快照：s1.md / s1.html …
  claims/
    claims.jsonl             # 原始 ledger
    claims.verified.jsonl    # 确定性核查后
    claims.llm-verified.jsonl# 独立 LLM 复核后（可选）
  outputs/
    audit.md                 # ★ 人读：风险排序的问题清单 + 建议动作
    audit.json               # ★ 机读结论
    conflicts.md / .json     # 跨来源口径冲突
    verification.md / .json  # 确定性核查明细
    report.md                # 报告骨架 + 证据表（研究模式）
  logs/ self-check/ sources/
```

退出码（可做 CI / 发布前门禁；`vr audit`、`python scripts/audit.py`、`python scripts/run.py audit` 三处一致）：
`0` 没有不安全结论；`1` 发现问题（未引用 / 张冠李戴 / 编造 / 方向反转 / 跨源冲突 / 证据不足
`partially_supported` / 部分来源缺失）；`2` 无法核查（报告不存在、无来源、无可用快照、参数错误）。

## 宿主形态：skill + CLI

VeriResearch 是 **skill-first**：

- 根目录 `SKILL.md` 是源文件，定义核查流程与硬规则；
- `python scripts/build_hosts.py` 生成两个宿主包：
  - `hosts/claude-code/`：Claude Code 插件（`.claude-plugin/plugin.json` + `/veriresearch` 命令 + skill）；
  - `hosts/cherry/skills/veriresearch/`：Cherry skill 目录。
- 它**不是 MCP server**，也不绑定具体模型；LLM 复核可以是任意 CLI 或 OpenAI-compatible API。

安装到 Cherry Studio：

```powershell
python scripts/build_hosts.py
Copy-Item -Recurse -Force D:\VeriResearch\hosts\cherry\skills\veriresearch `
  "$env:APPDATA\CherryStudio\Data\Skills\veriresearch"
```

安装到 Claude Code：

```powershell
Copy-Item -Recurse -Force D:\VeriResearch\hosts\claude-code\skills\veriresearch `
  "$HOME\.claude\skills\veriresearch"
```

装好后在对话里说「用 VeriResearch 核查这份报告」，或 `/veriresearch`。

## 存储位置

默认写到 `<项目目录>/runs`（仓库本身）或 `~/VeriResearch/runs`（复制到别处时）。
解析顺序：`--root` → `VERIRESEARCH_OUTPUT_ROOT` → `config/local.json` 的 `output_root`
→ 仓库内 `runs/` → `~/VeriResearch/runs`。非交互环境会打印最终目录，不会静默落盘。

## 大型抓取 / 多任务

- 抓取是确定性的：`vr fetch` 用本地多 worker 并行、按域名限流、重试、内容 hash 去重，**0 agent turn**。
- 需要「在站内搜索、判断、抽取结构化事实」时用 `scripts/fanout.py`：一个任务一个 agent，输出 `outputs/<task-id>.md`。
- 纯页面抓取不要用 agent。

## 安全与已知边界

- **快照可信**：verify 只接受 `runs/<id>/snapshots/` 下的路径，并重算 sha256；
  路径穿越或 hash 不一致 → `not_found`。
- **hash 根锚定**：抓取时把每个快照的 hash 写入 `manifest.json`（外加 `sources_sha256`）。
  `sources.jsonl` 和 `snapshots/` 在同一可写目录里，只靠 ledger 自证是没用的；两份对不上 →
  判 `ledger-mismatch`（`not_found`），证据级别最高 V1。
- **重复内容不冒充独立佐证**：同一份字节被两个 URL 提供时，后者的 claim 标 `duplicate_of`，
  证据级别降到 V1，notes 写明「not independent corroboration」。
- **状态诚实**：抓不到真实 HTTP 状态码就记 `status: unknown`，不伪装成 200；
  明显错误页（404/403/验证页）会被识别并拒绝进入证据链。
- **数字/期间/单位**：`value=5` 不匹配 `1500`；claim 中的数字必须在引文中出现；
  `亿元/亿`、`万人/万` 视为同一单位。
- **方向/否定**：claim 与引文的方向词相反（增长 vs 下降、含否定）→ `contradicted`。
- **统计口径**：来源限定「规模以上 / 重点平台 / 上市公司 / 样本」而断言没写 → `partially_supported`。
- **中文数字**：`百分之三十`、`三成`、`三千五百万` 会归一成数字后再比对。
- **近似引用**：找不到精确数字时，±1% 以内的最近数字只给「近似」降级，不会被当成精确支持。
- **时效**：能从 HTML meta/JSON-LD 提取 `published_at` 时检查 freshness；
  提取不到会标 `freshness unchecked`，不假装已验证。
- **自检**：`report` / `audit` 生成物会写 `self-check/*-check.json`（存在性、编码、长度、标题）。
- **SSRF**：默认拒绝 http(s) 的 private/loopback/link-local 地址；
  内网调研需显式设 `fetch.allow_private_networks=true`。
- **来源独立性**：统计 unique domains/publishers、重复内容组、每来源被引用次数。
- **仍未做**：retraction/DOI 检查、URL 可达性复检、强制第二来源、外部报告扩充的 benchmark（进行中）。
- **LLM 复核是建议，不是保证**：它只读 claim + quote + snapshot；`ambiguous` 留给人工。

## 工程与 CI

- 核心零第三方依赖（只用标准库）；`scrapling`（抓取后端）与 `pypdf`（PDF）都是可选。
- 单元测试：`python -m unittest discover -s tests`（688 条，不联网）。
- 基准门禁：`python scripts/bench.py`（recall / false alarm 低于阈值即非零退出）。
- CI：`.github/workflows/ci.yml` 在 Ubuntu + Windows × Python 3.10–3.13 上跑测试与基准，
  并验证基准可复现（跑两次结果必须一致）。
- Lint（可选）：`pip install ruff && ruff check scripts tests`（配置在 `pyproject.toml`）。
- 初始化了 git 仓库；`runs/`、`config/local.json` 不纳入版本控制。

## 设计原则

1. **Audit-first**：先证明「这份报告站不住的地方」，再谈生成。
2. **No snapshot, no evidence**：没有运行时快照的 URL 不算证据。
3. **引文由程序切**：quote 是快照的子串，消灭「手抄引文」与「引文美化」。
4. **Deterministic first**：数字/单位/期间/方向/hash/冲突先用代码判；模型只做语义判断。
5. **Writer ≠ judge**：核查者不能是写作者，也读不到报告与作者推理。
6. **Local-first**：快照、claim、run 记录都在本地；云模型只拿到必要片段。
7. **Thin skill, thick data**：`SKILL.md` 保持小；知识放在 `docs/`、`recipes/`、`library/`。
8. **No general orchestration**：固定流水线；多 agent 只用于并行取源和独立核查。

## 目录

| 路径 | 用途 |
|---|---|
| `SKILL.md` | 宿主 agent 的入口 skill（核查流程 + 硬规则） |
| `PROJECT.md` | 产品定义、目标用户、指标、路线图 |
| `docs/STRATEGY.md` | 定位决策书（为什么不做生成器） |
| `docs/AUDIT-2026-11.md` | 技术审计：问题清单与修复对照 |
| `scripts/audit.py` | ★ 报告核查：report → claim ledger → 证据包 |
| `scripts/ingest.py` | 输入解析：md/txt/html/docx/pdf（stdlib 优先，可选 pypdf） |
| `scripts/conflicts.py` | 跨来源数值冲突检测 |
| `scripts/run.py` | CLI：init/discover/fetch/verify/report/status/audit/run |
| `scripts/verify.py` | 确定性核查（快照/引文/数字/方向/口径/hash） |
| `scripts/fetch.py` | 本地抓取与快照（状态诚实、错误页识别、去重） |
| `scripts/llm_verify.py` | 独立 LLM 复核（V3，`--workers` 并行） |
| `scripts/repair.py` | 改写候选 + 应用 + 自动重跑（不覆盖原 ledger） |
| `scripts/cli.py` | `vr` / `veriresearch` 统一入口（含 `doctor`） |
| `scripts/bench.py` | 离线基准：注入错误检出率与误报率 |
| `bench/` | 基准用例（`cases.json`）与结果（`RESULTS.md`） |
| `.github/workflows/ci.yml` | CI：测试 + 基准 + 基准可复现性 |
| `schemas/` | claim/source/run 的 JSON Schema |
| `recipes/` | 任务配方：`report-verification.md`（主）、`market-research.md` |
| `tests/` | 不依赖外部模型的单元测试 |
| `research/` | 竞品与学术工具一手调研档案 |

## 与同类项目

| | GPT Researcher / STORM / OpenAI DR | FActScore / ALCE / RefChecker | VeriResearch |
|---|---|---|---|
| 主要产出 | 带引用的报告 | 一个分数 | **逐条证据包** |
| claim 级核查 | 无承诺 | 有（评测用） | **有（产品用）** |
| 来源快照留存 | 无 | 无 | **有（sha256）** |
| 可离线复验 | 否 | 否 | **是** |
| 数字/口径/时效检查 | 否 | 否 | **是** |
| 报告生成能力 | 强 | — | 弱（不竞争） |

结论：不在「生成」上竞争，在「取证」上补位。详见 `docs/STRATEGY.md`。

## 许可

MIT，见 `LICENSE`。
