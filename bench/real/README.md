# Real-report benchmark（dev split）— 使用与口径说明

本目录实现 `bench/real/spec.md` 定义的**真实报告基准（dev split）**评分器：
用人工句子级标注（`labels/*.jsonl`）评分 `vr audit` 对真实报告的实际输出。
数据格式/标注协议/指标定义以 [spec.md](spec.md) 为准，本文件只补充**怎么用**
和**读数字时必须一起给出的边界**。

> **任何对外数字都必须标注 "dev split"**，并同时附上本文 §7 的效力边界。
> 这是 6 份报告、约 35 条标注的小样本，不是公开榜单，也不能和 `bench/cases.json`
> 的自编用例数字混用；95% 置信区间很宽。

---

## 1. 一次跑分

```bash
# 人类可读记分卡（stdout），警告/门禁原因走 stderr；退出码见 §4
vr bench-real --cases-dir bench/real/cases --labels gold

# 机器可读：stdout 只有纯 JSON（stderr 可有人类表格/警告）
vr bench-real --cases-dir bench/real/cases --labels gold --json

# 双标注原始文件（裁决前）也能跑，用于看标注一致率而非最终口径
vr bench-real --cases-dir bench/real/cases --labels labeler-a --verbose

# 门禁：不达标 rc=1
vr bench-real --cases-dir bench/real/cases --labels gold \
  --min-unsafe-recall 0.8 --max-false-alarm 0.15
```

也可以用 `python scripts/bench_real.py ...`（参数相同）；`vr` 只做子命令分发。

| 参数 | 说明 |
|---|---|
| `--cases-dir` | case 根目录，默认 `bench/real/cases` |
| `--labels gold\|labeler-a\|labeler-b` | 用哪份标注评分，默认 `gold` |
| `--json` | stdout 纯 JSON；人类表格/警告走 stderr |
| `--verbose` | 输出未匹配标注、与 gold 不一致的判定明细 |
| `--min-unsafe-recall` | `unsafe_recall` 下限（含），不达标 rc=1 |
| `--max-false-alarm` | `false_alarm_rate` 上限（含），超标 rc=1 |

**不联网**：每个 case 在自己的临时 run 目录里离线审计（`allow_fetch=False`,
`llm_mode="none"`）；跑完后临时目录自动删除，磁盘上不留 run。

---

## 2. 数据格式（`bench/real/cases/<case_id>/`）

```
case.json         # 元数据 + provenance（URL、抓取时间、快照 sha256）+ split
report.md         # 待审计报告（含 [n] 引用标记 + 参考来源 URL 列表）
sources.jsonl     # fetch 产物：source_id/url/final_url/fetched_at/content_hash/snapshot_path
snapshots/        # 与 sources.jsonl 对应的真实快照字节（离线复验的唯一依据）
labels/           # gold.jsonl / labeler-a.jsonl / labeler-b.jsonl
```

`case.json` 必填/常用字段：`case_id`、`title`、`domain`、`language`、`split`
（必须是 `dev`）、`expect_conflict`（可选 `true/false`，参与 case 级冲突准确率）、
`report_generator`、`created_at`，以及 `sources[]` provenance 数组：
`{marker, source_id, url, fetched_at, snapshot, snapshot_sha256}`。
`case.json.sources` 会与 `sources.jsonl` 交叉校验（source_id 必须存在、url /
snapshot_path / sha256 必须一致），不一致按数据损坏处理（rc=2）。

`labels/<mode>.jsonl` 每行（spec §3 的字段，`claim_category` 为新增可选字段）：

```json
{"label_id":"case#1","case_id":"case-x","sentence":"2024 年营收达 495.50 亿元",
 "expected_verdict":"supported","claim_category":"number","defect_type":"",
 "reason":"快照逐字","annotator":"labeler-a","confidence":"high"}
```

- `expected_verdict` ∈ `supported / partially_supported / contradicted /
  not_found / stale / inference`。**`inference` 不计入评分**（见 §5）。
- `claim_category` 可选 ∈ `number / period / direction / citation / scope /
  statement`；缺失归 `uncategorized`，只影响 `category_metrics` 分组。
- `sentence` 必须与报告原文一致（去掉 `[n]` 标记后按空白归一）。
- `labels/<mode>.jsonl` 缺失的 case 会**跳过并在 stderr 警告**，不进入任何分母；
  全部 case 都缺标注时 rc=2（不能把"没标注"伪装成 0 分或满分）。

`sources.jsonl` 的 `content_hash` 必须与 `snapshots/` 里**写入磁盘的字节**一致。
快照一律用 `write_bytes` 写：先 `write_text("\n")` 再用 `text.encode()` 算哈希，
在 Windows 上文件是 `\r\n`、哈希却是 `\n`，必然对不上（本项目踩过这个坑）。

---

## 3. 评分流程（脚本内部）

1. `load_case()` 校验 `case.json` / `report.md` / `sources.jsonl` / 每个快照文件，
   并**重算**每个快照的 sha256 与 `content_hash` 比对；任何缺失/损坏 →
   `BenchDataError`（CLI rc=2）。
2. `run_case()` 建临时 run：按 `sources.jsonl` 复制引用的快照字节，
   `sources.jsonl` 原样复制（若 `content_hash` 不是规范的 `sha256:<hex>` 才重写），
   写 `manifest.json`（`schema=veriresearch.run.v1`、`run_id=case_id`、
   `snapshot_hashes`、`sources_sha256`），**然后**调用
   `audit.audit_report(report, run_dir, cfg, allow_fetch=False, llm_mode="none")`；
   audit 之后不再改写 `sources.jsonl`。最后用 `evidence.verify_pack()` 验一遍
   证据锚（`sources_sha256` / `manifest_snapshots` / 快照哈希 / 无孤儿快照都要过）。
3. `match_labels()` 把审计产出的 claim 与标注**一对一**匹配：先精确、再包含、
   最后 `difflib >= 0.90`；同一阶段内 difflib 分高者优先，一个 claim 不会给两个
   label 用（句子归一化 = 去 `[n]`、空白折叠、首尾标点剥离）。
4. `score()` 汇总 spec §4 指标 + 本文 §5 的附加口径。

---

## 4. 退出码与 JSON 契约

| rc | 含义 |
|---|---|
| 0 | 跑完且未设门禁，或门禁达标 |
| 1 | 门禁不达标（stderr 打印 `BENCH-REAL FAILED: ...`，stdout 仍有记分卡） |
| 2 | 数据缺失/损坏：cases 目录不存在、case 文件损坏、没有可用标注等 |

`--json` 时 stdout 只包含一个 JSON 对象（`schema = veriresearch.bench-real/v1`），
不会混入人类表格或警告（它们在 stderr）。主要字段：
`split`、`labels_mode`、`n_cases`、`n_labels`、`n_defects`、`n_controls`、
`label_coverage`、`unsafe_recall`、`false_alarm_rate`、`exact_accuracy`、
`category_metrics`、`per_class`、`confusion_matrix`、`conflict_case_accuracy`、
`kappa`、`counts`、`cases[]`、`skipped_cases[]`、`unmatched_labels[]`、
`disagreements[]`、`boundary[]`。

库调用（主控可直接用）：`load_case(case_dir) -> dict`、
`run_case(case, config, workdir=None) -> dict`、
`match_labels(claims, labels) -> {label_id: claim}`、
`score(cases, labels_mode) -> dict`；其中 `score` 期望每个 case 字典带 `"run"`
（`run_case` 的返回值）、`"case_dir"`/`"path"` 与 `"case_id"`。

---

## 5. 指标口径（spec §4 + 实现约定）

| 指标 | 定义 | 0 分母约定 |
|---|---|---|
| `label_coverage` | 成功匹配到 claim 的 gold 标注 / 全部 gold 标注 | 0.0 |
| `label_coverage_scored` | 同上，但分母只含计分标注（不含 `inference`） | 0.0 |
| `unsafe_recall` | `expected != supported` 的缺陷中，被判 `verdict != supported` 的比例 | **1.0**（没有漏检对象） |
| `false_alarm_rate` | `expected == supported` 的对照中，未判 `supported` 的比例 | 0.0 |
| `exact_accuracy` | 与 gold verdict 完全一致的比例（分母 = 全部计分标注） | 0.0 |
| `per_class` | 每个 verdict 类的 P/R/F1 + support/predicted | P/R/F1 记 0.0 |
| `confusion_matrix` | 行 = gold，列 = 判定；`<unmatched>` = 没抽出对应 claim | — |
| `conflict_case_accuracy` | `expect_conflict` 与 `outputs/conflicts.json` 是否非空一致的比例 | 无标注 case 时 `null` |
| `category_metrics` | 按 `claim_category` 分组的 unsafe_recall / false_alarm_rate / exact_accuracy | 同上面各条 |
| `kappa` | 双标注（labeler-a vs labeler-b）Cohen's kappa，按归一化句子对齐 | 缺原始文件时 `null` |

关键约定（都是**保守**方向，不替核查器藏错）：

- 缺陷**没匹配到 claim** 也算"漏检"（分母含它，分子不含）；对照**没匹配到 claim**
  也不算干净（计入误报）。这与 `scripts/bench.py` 的 "只有 supported 才算通过" 一致。
- `label_coverage` 的分母含 `inference` 标注（spec §2 说它"供覆盖统计"），但
  `inference` 不进任何评分指标；`n_inference` 与 `label_coverage_scored` 一起给出。
- `exact_accuracy` 的分母是全部计分标注：没抽出 claim 的 gold 不算"判定一致"。
- `unsafe_recall` 的分子是"判非 supported"，所以判成 `partially_supported` /
  `not_found` / `contradicted` / `stale` 都算"发现"；`exact_accuracy` 才是严格全对。
- `n_defects + n_controls = n_scored`；`n_labels = n_scored + n_inference`。

---

## 6. 首次冒烟记录（2026-11-26，dev split；非最终结论）

`vr bench-real --cases-dir bench/real/cases --labels gold`，6 个 case、35 条标注
（9 缺陷 / 26 对照 / 0 推断）；`--labels labeler-a` 的总体指标与 gold 相同
（裁决后 2 条标注的 verdict/类别互换了，正好抵消；两者的 `category_metrics` 不同）：

| 指标 | 值 |
|---|---|
| label_coverage | 1.0000 (35/35) |
| unsafe_recall | **0.7778 (7/9)** |
| false_alarm_rate | **0.1538 (4/26)** |
| exact_accuracy | 0.7429 (26/35) |
| conflict_case_accuracy | 1.0000 (6/6) |
| kappa（labeler-a vs b） | 0.7973 (n=35)，满足 spec §3.4 的 `< 0.6 重标` 门槛 |

按类别看，`number` 最强（19 条：recall 1.0 / 误报 0.0625 / exact 0.89），
`period` 最弱（5 条：recall 0.3333 / 误报 0.5 / exact 0.2）；`statement`
recall 1.0 但误报 0.3333、exact 0.5714。

`--verbose` 暴露的**真实能力缺口**（属于核查器语义层/V3 边界，不是评分逻辑问题）：

1. **表格跨行/同表错配**：py313-03 的 "3.13 bug 修复到 2030-10"（表里 3.13 行
   是 2026-10，2030-10 属 3.14 行）和 "3.14 于 2026-10-09 发布" 都被判
   `supported`（gold 均为 `not_found`）→ 2 条 period 漏检；同 case 的
   "3.12 已停止安全支持" gold `contradicted` 却判 `not_found`（仍计检出，但 exact 错）。
2. **纯文本陈述定位不到 quote**：py313-02 "需要单独可执行文件 / 错误信息" 被判
   `not_found`（gold `supported`）→ 2 条 statement 误报；py313-01
   "free-threaded 模式默认启用" gold `contradicted` 判 `not_found`（仍不安全，exact 错）。
3. **跨语言日期**：py313-01 "2024 年 10 月 7 日" vs 快照 "October 7, 2024" 被判
   `partially_supported`（gold `supported`）→ 对照误报。
4. **约数**：cn-webnovel-02 "约 4 万部" gold `supported` 判 `partially_supported`
   → 对照误报；"日本市场增长率 80%"（源 180%）gold `not_found` 判
   `partially_supported`（方向/数字未判严格，仍计检出但 exact 错）。

这些数字和缺口是 dev split 现状，**不要为了让指标好看去调评分匹配逻辑**；
改进应发生在核查器（尤其是 V3 语义复核）而不是记分卡。


---

## 7. 效力边界（引用任何数字时必须一起给出）

- 规模小：6 份报告、约 35 条标注，不是榜单；95% CI 很宽。
- 报告由本会话模型按真实 AI 报告风格撰写，存在作者-模型同源偏差。
- 标注者是 AI（双人独立 + 裁决），不是人类专家；kappa 只说明内部一致性。
- 快照冻结于 2026-11；来源网站随时会改，复验以快照 sha256 为准。
- 未覆盖：`stale`、V3 语义层、跨语言大段引用、PDF/docx 报告。

---

## 8. 复验 / 新增 case

- 复验单次 run 的证据锚（`run_case(..., workdir=...)` 会保留 run 目录）：
  `vr evidence verify <run_dir>`；锚串用 `vr evidence anchor <run_dir>`。
- 新增 case 的步骤见 [spec.md](spec.md) §6：冻结真实来源快照 →
  写真实风格报告（混入 2–4 个真实错误 + 3–5 个 control）→ 双人独立标注 →
  裁决出 `gold.jsonl` → 跑 `vr bench-real`，结果与 kappa 一起写进
  `bench/real/RESULTS.md`（必须带 dev split 声明与本文效力边界）。
