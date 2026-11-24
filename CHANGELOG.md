# Changelog

## v0.2.3 (2026-11-24) — V3 用「宿主 agent / 子代理」当复核者

### Added
- **宿主复核模式（host mode，零 API key）**：`vr audit --llm host` 生成
  `llm-verification/host/pack.md`（含逐条 prompt 与严格输出契约）与空的
  `verdicts.jsonl`；宿主 agent 或其开的子代理读包后写 JSONL 判定，
  再用 `vr verify-host --run <id> --verdicts <file>`（或 `audit ... --verdicts`）回填。
  - 复核包默认列出**全部事实 claim**：确定性层无法知道哪条 `supported` 其实是错的
    （例如把「A 高于 B」写反）。`--only-unsafe` 可只收不确定项。
  - 校验严格：未知 `claim_id` / 非法 verdict / 坏 JSON 会被拒绝并计数；
    缺失的 claim 保留确定性结论并标 `llm_verdict=skipped`；只有**更严格**的判定才覆盖确定性结论。
- `--llm auto` 在未配置外部复核模型时**自动生成宿主复核包**并在 audit.md 标「待回填」，
  不再静默跳过 V3。
- 实测：比较级方向写反（来源「A 120 高于 B 100」，报告写「B 100 高于 A 120」）
  确定性判 `supported`，宿主 V3 复核判 `contradicted`；证据包
  `runs/20261124-224318-host-v3-demo/`，记录见 `bench/RESULTS-semantic.md`。
- `vr verify-host` 命令（`cli.py` 新增映射）。

### Changed
- V3 的定位明确为「宿主 agent 就是复核者」：本机模型走 DeepSeek Harness 账号态 provider，
  没有可直接调用的明文 API key；子代理继承当前会话模型且与写作者上下文隔离，满足 writer ≠ judge。
- 文档：SKILL.md / README / docs/AUDIT-2026-11.md §11 增加宿主复核协议与边界说明。

### Tests
- 194 → **200** 条（新增 `tests/test_host_verify.py`：pack 生成、verdict 回填翻转、
  坏行拒绝、缺失保留、`--only-unsafe` 收窄）。

## v0.2.2 (2026-11-24) — 把最后一圈闭环接上

### Added
- **V3 独立语义复核接线**：`vr audit --llm auto|none|command|openai`。
  `auto` 只在配置了复核模型时运行；未运行会在 `outputs/audit.md` 明确写
  「V3 未运行 + 原因 + 如何启用」，不假装跑过。LLM 比确定性更宽松时不覆盖确定性结论，
  复核命令挂掉也不影响审计主体。
- **PDF / Word 输入**：新增 `scripts/ingest.py`。docx 用标准库（zip + XML）；
  PDF 后端降级 `pypdf → PyPDF2 → PyMuPDF → pdfminer → pdftotext → 内置 stdlib`。
  CJK/CID 编码与扫描件按「可读率 <30%」诚实失败并给出建议，不输出乱码。
- **修复闭环**：`repair.py` 为每条问题 claim 生成 0–3 条改写候选（引文必为快照原样切片），
  `--apply safest|aggressive` 应用后自动重跑确定性核查，写 `claims.repaired.jsonl`，
  不覆盖原 ledger；判定变差自动回滚并标 `rejected_regression`。
- **口径词检查**：claim 漏掉「规模以上 / 重点平台 / 上市公司 / 样本」等限定词，
  或来源口径比断言更窄 → `partially_supported`。
- **中文数字归一**：`百分之三十`、`三成`、`三千五百万` 归一后再比对。
- **近似引用告警**：无精确锚点时找 ±1% 内的最近数字，判 `partially_supported` 并写差异百分比。
- git 仓库初始化 + `.github/workflows/ci.yml`（Ubuntu/Windows × Py3.10–3.13 跑单测与基准，
  另有「基准两次结果必须一致」的可复现性 job）；`ruff` 配置。

### Fixed
- 图片 URL / 日期路径里的数字（`.../2018/0510/x.jpg`）不再被当成近似匹配证据，
  否则会产生假的「张冠李戴」指控。
- `canonical_number` 对超过 15 位的数字串返回 None（文件名/ID 会退化成浮点指数导致假匹配）。
- 中文数字引文（`百分之三十`）与 claim（`30%`）之间的单位检查不再误判。

### Changed
- 版本号单源：`scripts/cli.py` 从 `pyproject.toml` 读取，测试断言与 `SKILL.md` 一致。
- 清理仓库冗余：删除可再生的 `hosts/` 生成副本（改为 `.gitignore` + 一条命令生成）、
  未使用的 `library/` 脚手架、过时的 `MIGRATION.md`、旧 demo run、`config/local.json`、
  以及所有 `__pycache__`。

### Tests
- 155 → **194** 条，全部通过（新增 `test_ingest.py`、`test_repair_rewrite.py`、`test_llm_audit.py`）。

## v0.2.1 (2026-11-24) — 把「准不准」变成可测的数字

### Added
- **公开离线基准 `bench/`**：`bench/cases.json`（9 个核心用例 + 5 个「已知能力边界」用例）、
  `scripts/bench.py`、`bench/RESULTS.md`、`vr bench`。
  当前实测：注入错误检出 11/11，对照误报 0/16；已知边界 2/5 达到期望（明示，不删除）。
  退出码/阈值可作 CI 门禁。
- **hash 根锚定**：抓取时把 `snapshot_hashes` + `sources_sha256` 写入 `manifest.json`；
  verify 比对 manifest 与 `sources.jsonl`，不一致判 `ledger-mismatch` → `not_found`。
  这样「改快照 + 改 ledger hash」也会被发现。
- `verification.json` 新增 `manifest_anchors`、`duplicate_sources`。
- `self-check/*-check.json`：`report` / `audit` 现在对生成物跑确定性自检（`checks.py` 终于接线）。

### Fixed
- 重复内容来源不再冒充独立佐证：`duplicate_of` + notes + 证据级别降到 V1。
- `parse_date` 不再丢月份（`2025年7月`、`20250718`、`2025/07`、`2025.07` 正确解析）。
- `llm_verify._excerpt` 改为空白不敏感定位，与确定性匹配口径一致（避免有效 claim 被 LLM 误杀）。
- `llm_verify` 发现 `claims.jsonl` 比 `claims.verified.jsonl` 新时告警，提示先跑 `vr verify`。
- 引文最小上下文阈值改为「至少 4 个 CJK 字符」，修掉 `2024年营收10亿元` 这类短句被拒绝的问题。

### Changed
- `audit` 的 `passed` 只算 `supported` / `inference`，`partially_supported` 单独计为「证据不足」。
- 同期间同单位但指标不同的数字改为按「单位+期间」分组列出（不冒充冲突），并截断到 6 条。
- `SKILL.md` / `PROJECT.md` / `docs/STRATEGY.md` / `docs/AUDIT-2026-11.md` 指标与边界同步更新。

### Tests
- 142 → **155** 条，全部通过（新增 `test_bench.py`、`test_anchors.py`）。

## v0.2.0 (2026-11-24) — 从「生成可核查报告」转向「核查已有报告」

定位切换：主入口从 `run`（生成）变为 `audit`（核查）。依据见 `docs/STRATEGY.md`，
问题证据与修复对照见 `docs/AUDIT-2026-11.md`。

### Added
- `scripts/audit.py`：报告 → 自动解析/断句/引用解析 → 抓取快照 → 数字锚点定位 →
  **从快照原样切引文** → claim ledger → 证据包。产出 `outputs/audit.md/json`。
- `scripts/conflicts.py`：跨来源数值冲突检测（同单位 + 同期间 + 同指标 + 不同来源），
  另报「同期间不同指标」的低置信组。
- 张冠李戴检测：数字不在所引快照里但在另一个来源里 → 给出「应改为 sX」。
- 未引用检测：有数字但没有引用 → 自动在全部来源中搜索并给出「建议补引用」。
- `scripts/cli.py` + `pyproject.toml`：`vr` / `veriresearch` 命令，含 `doctor`。
- `recipes/report-verification.md` 重写为核查配方；`examples/market-research/` 新增
  埋错报告与期望输出。
- `docs/STRATEGY.md`（定位决策书）、`docs/AUDIT-2026-11.md`（技术审计与修复对照）、
  `research/competitor-scan-2026-11.md`（同类项目一手调研）。

### Changed
- 核查硬化：方向/否定一致性（相反 → `contradicted`）、文本重合度、引文过短保护、
  hash/来源绑定缺失最高 V1、`status` 未知不再当 200。
- 新增 `unsafe` 口径（not_found + contradicted + partially_supported + stale + ambiguous）；
  `verify` / `report` / `audit` 发现问题即非零退出（可做发布前门禁）。
- citation coverage 只统计叙述正文（排除生成表格），不再自证 100%。
- `report.md` 拆出「证据不足（不得当作事实使用）」小节，`partially_supported` 不再混入已核事实。
- 抓取：真实状态或 `status_source=unknown`；错误页识别并拒收；`fetch.use_proxy`（默认直连）；
  按 content-type 分流、`fetch.max_bytes` 截断；scrapling 超时；`sources.jsonl` 追加不覆盖、
  同 URL 复用、`source_id` 稳定。
- 搜索：`discover` 增加相关性门槛，返回无关结果时报错而不是假装成功。
- 可移植性：移除硬编码 `D:\VeriResearch\runs`；输出根六段解析；`find_run` 支持
  `--root`/env/config/last_root；并发建 run 重试；配置原子写、只读目录不崩、EOF 回退。
- `SKILL.md` / `PROJECT.md` / `README.md` 按新定位重写。
- hosts 重新生成（0.2.0，含 audit/conflicts/docs），复制到别处可用（实测 output_root 落到 `~/VeriResearch/runs`）。

### Fixed
- `_read_urls` 把 JSONL 当 JSON 解析崩溃；缺文件直接 traceback。
- `--agent-command` 在默认 `mode=local` 下不生效。
- `verification.llm.enabled=false` 无效；`llm_verify` 未配置模型时不给下一步。
- Windows BOM 导致 `read_json`/claims/报告读取失败。
- `schemas/claim.schema.json` 缺新字段（`additionalProperties: false` 会判非法）。

### Tests
- 57 → **142** 条，全部通过。新增 `test_audit.py` / `test_conflicts.py` /
  `test_verify_hardening.py` / `test_fetch_fixes.py` / `test_portability.py`。

### Known limits（未修，见 `docs/AUDIT-2026-11.md` 第 9 节；v0.2.1 已修大部分）
- 语义层（夸大、范围、相关性、论证质量）仍需独立 LLM 或人工。
- `inference` 可被滥用（报告必须显式标注）。
- `published_at` 依赖抓取路径（`scrapling:get` 只产 md）。
- 中文省略号拼接引文、中文数字换算、四舍五入引用会假阴性。
- 无 git/CI（`bench.py` 已可作门禁）。

## v0.1.2 — 证据链硬化
快照路径 containment、hash 重算、数字 token 边界、claim 数字/单位校验、`published_at`、
`claim_id` 校验、`ambiguous`、coverage 重算、SSRF 防护、`quote_match`、来源独立性、
`--workers` 并发核查、`repair.py`。

## v0.1 — MVP
CLI + claim schema + 并行抓取（按域名限流/重试/去重/可选 agent fallback）+ 任务级 fan-out +
快照 + 确定性核查 + 独立 LLM 核查 + 存储位置询问 + 报告骨架 + 宿主包。
