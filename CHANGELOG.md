# Changelog

## v0.3.2 (unreleased) — 输出层收口（Phase A）+ 契约守护

### Added
- `scripts/ui.py`：结果/机器 JSON/诊断三条通道（`VR_QUIET` / `VR_VERBOSE`），`log_event` 可选 NDJSON 日志。
- `docs/OUTPUT-CONTRACT.md`：`--json` stdout 纯净、退出码、字节不变承诺、宿主建议。
- `tests/test_ui_contract.py`：通道行为 + 机器命令 stdout 纯净度守护（bench/gate/ci-preflight 等）。

### Changed
- `gate.py` / `ci_preflight.py` 的 JSON 与错误输出改走 `ui`（字节一致）。
- 旧模块 180 处 `print` 的分批迁移开始，未迁移部分由守护测试兜底（Phase B 继续）。

## v0.3.1 (unreleased) — 跨语言定性陈述 + CI 预检

### Added
- **跨语言定性陈述**：新增 `scripts/glossary.py`（可审计的中→英术语桥）；`locate_quote` 对无数字锚点的
  statement 做"主语句窗口 + 术语挑选"定位；verify 用 glossary+极性做确定性判定：
  极性相反（如"默认启用" vs "not enabled by default"）判 `contradicted`，
  其余一律 `partially_supported`（需 V3 语义复核）——**绝不自动 supported**。
  基准：recall 9/9、误报 2/26（0.077）、exact 31/35；剩余 2 个误报即"无术语桥接的跨语言陈述"。
- **`vr ci-preflight`**：本地 CI 预检（模板结构 + 基线/增量/新问题/host JSON 端到端模拟），
  第一次真实 GitHub Actions 前先 READY；`tests/test_r9_statement.py` 覆盖。

## v0.3.0 (unreleased) — 发布门禁（CI/宿主）+ 增量基线

把 `vr audit` 从"一个命令"变成"发布流程里的一道闸门"（护城河 #3 的可执行部分）。

### Added
- **`vr gate`**：profiles（`research` / `due-diligence` / `compliance`）、绝对阈值
  （冲突/未引用/未证实比例/证据级）、**增量基线**（只拦新增问题与回归，历史遗留只告警）、
  `--write-baseline`、`--strict`、三种模式（block / warn / host 一行 JSON）、
  `--json` 与 `--markdown` 输出；数据缺失一律 rc=2，不静默放行。
- **CI 模板**：`.github/actions/audit-gate/action.yml`、`examples/ci/audit-gate.yml`（含证据包 artifact
  与基线更新策略）、`.pre-commit-hooks.yaml`。
- **文档**：`docs/CI-GATE.md`（阈值、基线策略、宿主门禁、限制）；`config/gates/*.json` 三套口径并随包分发。
- **SKILL.md**：发布前必须过 gate 的硬规则（读 `allow_publish`，false 不得交付）。

### Tests
- 680 条测试全绿（skipped=1）；新增 `tests/test_gate.py` 17 条（绝对/增量/strict/warn/host/markdown/rc2）。

## v0.2.9 (unreleased) — 真实报告基准短板修复（期间/表格/日期/引文质量）

依据 `bench/real` dev split 首跑暴露的 4 个问题；改后 **unsafe_recall 9/9、误报 2/26、period 类 3/3**。

### Fixed
- **版本表行归属**：`3.13 的 bugfix 到 2030-10`（2030-10 属于 3.14 行）不再判 supported——
  表格按分支记录块校验数字归属（`audit._table_row_mismatch`）。
- **跨语言日期**：`2024年10月7日` / `2024-10-07` / `October 7, 2024` / `Oct. 7, 2024` 归一后比较
  （`util.extract_dates` / `date_matches`）；月份缩写 `Oct.` 不再被当作句末（否则引文丢月份）。
- **引文质量**：Markdown/HTML 链接与图片目标（如 `[](/img/.../top.jpg)`）不再能作为支撑引文。
- **版本号**：`Python 3.13` 的版本引用不再算作"缺失数字"，避免日期/特性句被误降级。

### Tests
- 663 条测试全绿（skipped=1）；新增 `tests/test_r7_period.py` 8 条回归。

## v0.2.8 (unreleased) — 真实报告基准 dev split + 3 个误报修复

### Added
- **真实报告基准（`vr bench-real`）**：`bench/real/` 数据集（6 份报告 / 35 条标注 / 2 个域，
  来源为真实网页快照，含 sha256 provenance）、双人独立标注（一致率 0.914，Cohen's κ=0.797）、
  评分器（unsafe_recall / false_alarm_rate / exact / per-class / category_metrics / conflict_case_accuracy /
  confusion matrix / disagreements）、`bench/real/spec.md` 与 `RESULTS.md`。
  首跑：unsafe_recall 7/9、false_alarm 4/26、冲突 6/6、数字类 3/3 检出。
- `tests/test_bench_real.py`、`tests/test_r6_bench_fixes.py`、`tests/test_r6_quote_choice.py`。

### Fixed（基准首跑抓到并修复的误报）
- 报告级**继承期间**不再要求出现在引文里（否则逐字支持的 claim 被降级）；
- **日期型 value+unit**（2029 + 年）不再套用中文计量单位校验（英文 `2029-10` 曾误判）；
- 同一数字出现在多个句子时，引文选择**优先词面重合度更高**的句子（440 亿的"重点平台"句曾挤掉逐字匹配句）。

### Known gaps（基准测得，未修，写在 `bench/real/RESULTS.md` §3）
- 表格页跨行数字定位（3.13 的 bugfix 行读到 3.14 的 2030-10）；
- 无数值定性陈述（statement）无锚点 → not_found；
- 跨语言日期/单位归一。

## v0.2.7 (unreleased) — 证据包标准 + 真实网络基线 + 结构减法收尾

### Added
- **证据包标准（`vr evidence`）**：`root` / `export` / `verify` / `anchor` 四个子命令；
  确定性 zip（排序、固定时间戳，同一 run 两次导出字节一致）+ `PACK.json`（逐文件 sha256 + pack_root）；
  离线验包链：快照实际哈希 vs ledger → `sources_sha256` vs manifest → manifest 锚 vs ledger →
  zip 内 PACK.json 逐文件 → 可选 `--expect-root` 包外锚。实测整包自洽重写内部验包 rc=0、
  带包外锚 rc=1（`anchor-mismatch`）。规范见 `docs/evidence-pack-v1.md`（含威胁模型与 CI 示例）。
- **真实网络行为基线**：`test_r5_fetch.py` + 工作区 `network_snapshot.py` 覆盖 10 条固定路由
  （200/GBK/302/404/软 404/WAF/超时/二进制/截断/5xx 重试），7 次运行字节一致。
- `tests/helpers.py`：共享测试 fixture（make_claim/make_run/run_audit/write_verdicts）。

### Changed
- **结构减法**：`verify._verify_claim_impl`（265 行/复杂度 63）拆成 8 个阶段函数；
  `llm_verify.merge_host_verdicts`（219 行/46）拆成 context/validate/merge；
  `fetch.fetch_one`（187 行/58）拆成 8 个阶段函数（42 行/12，fetch.py 最大复杂度 58→24）；
  `evidence._check_contents`（187 行/51）拆成 9 个检查函数。
  全库最大圈复杂度 63 → 51 → **50 以下**；每一步都由 `behavior_snapshot.py`（8 个离线场景）
  与 `network_snapshot.py` 做逐字节等价校验。
- `fanout._resolve_output`：修复 Windows `\\?\` 扩展路径前缀导致的随机 containment 误判
  （实测约 1/8 概率失败）；新增 `tests/test_r5_fanout_path.py`。

### Tests
- 519 → **607** 条全部通过（skipped=1）；bench 仍为 recall 11/11、误报 1/16、已知边界 4/6。

## v0.2.6 (unreleased) — 第三轮：P2 健壮性/安全/一致性

> 依据：2026-11-25 审计报告 §6.3/§6.4。详见 `docs/R3-FIXES-2026-11.md`。
> 测试 332 → **519**（新增 187 条 `tests/test_r3_*.py`）。

### Fixed
- **判定引擎**：`parse_date` 整串匹配（不再把"2025年7月15日发布"截成年初、非法日期返回 None）；
  `quote_ratio` 大快照限界（1.3MB 从 13s → 0.11s，精确子串语义不变）；否定检测按子句窗口 +
  奇偶翻转；`contradicted` 增加"数字在引文里"门槛；全角 `％` 归一；空文本 claim → not_found；
  缺 `claim_id` 回退 `c-auto-N`；空/损坏 ledger → rc=2 可读错误；status/url 格式不合法 → V1 上限。
- **输入解析**：docx zip 炸弹上限（条目/单条目/总量/压缩比）；PDF Flate 输出与页数上限；
  `pdftotext` 仅从绝对 PATH 目录发现（阻断 CWD 投毒执行面）；HTML `<script>/<style>` 状态机
  （字符串/注释内的结束标签不误判，未闭合保留后文）；mojibake 检测；>256MB 输入可读拒绝。
- **抓取/搜索**：agent 阶段单次调用 + 单 URL 总 deadline + stdout 2MB 上限；GBK 页面
  meta → utf-8 → gb18030 回退；4xx 不重试（408/429 除外）+ 指数退避；per-domain 域名归一；
  `raw_html_sha256` 入 ledger/manifest；discover 1MB 响应上限 / `utf-8-sig` / 引擎错误汇总；
  200+验证页（<800 字）拒收。
- **产物口径**：`report.py` 直跑按 unsafe 返回 1/0 并写 Gate 行；陈旧 V3 ledger 回退确定性 +
  `V3 stale` 警告；`run.py report` 复用同一 gate；repair 候选加主体/文本重合门槛，
  `laundered`/`repaired_unsafe` 显式计数且 rc≠0，崩溃不留半写产物。
- **CLI/配置/打包**：`--root` 全局；`last_root` 进解析链；`find_run` 校验并对跨 root 歧义报错；
  `fetch.retries/per_domain/max_parallel` 接线、`verification.level=V1` 真生效、其余键列
  `_reserved`；内置 `DEFAULT_CONFIG` + `data-files` 打包 config/schemas + CI 安装冒烟；
  `build_hosts --check`（LF、无绝对路径、可复现）；版本 0.2.6。
- **主体感知**：`locate_quote` 增加主体 token 评分/冲突标记（A 公司数字不再支撑 C 公司断言），
  跨源 auto-match 按覆盖度/主体/词面相似度排序；`verify` 消费 `quote_subject_mismatch`；
  `audit` 的 HTML 输入改走 ingest。

### Tests
- 519 条全部通过（skipped=1）；bench recall 11/11、误报 1/16、已知边界 4/6。

## v0.2.5 (unreleased) — 审计后的 P1 修复（判定正确性 / 抓取 / V3 回填 / 门禁）

> 依据：2026-11-25 审计报告 §6.2。详见 `docs/P1-FIXES-2026-11.md`。回归测试 219 → **332**。

### Fixed
- **英文报告**：支持 `.`/`!`/`?` 断句（小数/缩写/URL/域名保护），识别 `billion/million/trillion/percent`
  等单位；无单位的小数/大整数也算强数字；多事实拆分不再静默丢弃含数字的 chunk
  （实测 `495.50 billion` 事实曾从 ledger 消失）。
- **引用解析**：`[1,2]` 检查全部被引来源（不再假报"张冠李戴"）；`[1-3]` 展开；
  `【1】`、句号后置 `。[1]` 正确归属；多事实 chunk 继承整句引用（不再假报"未引用"）。
- **方向/用词判定**：混合方向引文不再关闭方向检查（用数字邻近判定，判不出则降
  `partially_supported`）；补齐 `涨价/降价/零增长/减亏` 等词表并引入 `flat`；短 claim
  不再豁免用词检查（`营收500亿` vs `净利润500亿` 不再 supported）。
- **中文数字**：归一化保数值（`30万亿` 不再变 300、`百分之十二点五` → 12.5%、`亿万` 不变）；
  `万亿` 进入单位表。
- **期间**：支持 `2024年1月`、`2024年1—6月`、`上半年`、`Q1`、`H1`、`2024-07`；
  不同月份不再被当成同一期间而误报口径冲突。
- **抓取**：`sources.jsonl` 并发写加锁（线程锁 + 跨进程锁文件）并原子写；子进程超时杀整棵
  进程树（`util.run_capture`）；错误页/软 404 标记扩充并对 `status unknown` 生效；URL 控制
  字符注入 blocked；RSS/Atom/XML/CSV/Markdown 作为文本接收；`max_bytes` 按 UTF-8 边界截断。
- **V3 回填**：坏行整体拒绝（`--allow-partial` 保留旧行为）；重复 `claim_id` 拒绝；
  verdict 必须带 `claim_sha256`（与 pack 绑定，拒绝跨 run/旧包/包外判定）；BOM 容错；
  openai 后端默认直连（尊重 `fetch.use_proxy`）；多子代理顺序回填改为累积合并。
- **CLI/配置**：环境变量优先于 `config/local.json`（与 README 一致）；`local.json` 类型错误
  不再 traceback；`vr run` 部分源失败 → rc=1 + `completed_with_issues`；非 UTF-8 控制台不再崩。
- **基准/CI**：`bench/cases.json` 增加 `meta` 门禁（改期望即 exit 1）；误报口径改为严格
  supported（`0/16` → **`1/16`**，跨语言对照的 partially_supported 计入误报）；测试与基准
  日期相对化（不再 2027-08 必然变红）；CI 去掉 `|| true`、加 `PYTHONUTF8`、加 CLI 冒烟与
  `bench --write` 校验。

### Added
- `tests/test_p1_english.py`、`test_p1_audit_refs.py`、`test_p1_judgment.py`、`test_p1_fetch.py`、
  `test_p1_llm.py`、`test_p1_cli.py`、`test_p1_bench.py`、`test_cli_e2e.py`（共 113 条）。
- `docs/P1-FIXES-2026-11.md`。

## v0.2.4 (unreleased) — 审计后的 7 个 P0 修复

> 依据：2026-11-25 独立审计（7 路并行 + 端到端实测）。原则是"不放宽承诺，只兑现承诺"，
> 拿不到证据就降级，不继续给 supported / V2 / V3。详见 `docs/P0-FIXES-2026-11.md`。

### Fixed
- **SSRF（P0）**：`fetch` 的 302 重定向现在逐跳重新校验，`ftp` 等非 http(s) 跳转与
  内网/回环目标一律拒绝；响应 `final_url` 再校验一次。
- **引文伪造（P0）**：`quote_match="exact"` 只在归一化后**连续子串**时成立；fuzzy（≥0.9）
  降为 `partially_supported` + V1，不再判 supported。
- **hash 锚定（P0）**：manifest 锚定状态参与证据级（无锚定 / ledger 文件被改 → 最高 V1）；
  `manifest.sources_sha256` 现在会被校验（此前只写不读）。
- **V3（P0）**：回填时重算快照哈希与锚定；只有确定性层为 V2 才授予 V3；快照失效的 claim
  进 `jobs.json.blocked`，不再带着空摘录进入复核包。
- **门禁/退出码（P0）**：`vr audit`、`scripts/audit.py`、`run.py audit` 合并为单一实现；
  `partially_supported` / 部分来源失败 → 退出 1；无法核查 → 退出 2（此前分别为 0 / 1）。
- **年份样数字（P0）**：`2024亿元`、`2023万辆` 不再被当成"年份"而整句丢弃；
  4 位数字带非年份单位时按金额/数量处理。
- **`--run` 数据损坏（P0）**：研究模式 run 默认拒绝就地复跑（exit 2，需 `--in-place`），
  不再覆写其 `claims.verified.jsonl` / `verification.*` / manifest 计数。

### Added
- `tests/test_p0_regressions.py`（19 条）逐条锁死上述 7 个 P0。
- `docs/P0-FIXES-2026-11.md`：修复说明、行为变化、仍未解决项。

### Tests
- 200 → **219** 条，全部通过（skipped=1）；`bench.py` 仍为 11/11；误报口径收紧后为 1/16（见 v0.2.5）。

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
