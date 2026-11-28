# Real-report benchmark — spec v0.1（dev split）

> 目标：回答"这个核查器对**真实写法的报告**到底有多准"，而不是用自编 9 个用例自证。
> 本文件定义数据格式、标注协议、指标与效力边界。**这是 dev split，不是公开榜单。**

## 1. 数据集是什么

`bench/real/cases/<case_id>/` 每个 case 是一份"已写好的报告 + 它引用的真实来源快照"：

```
case.json         # 元数据 + provenance（URL、抓取时间、快照 sha256）+ split
report.md         # 待审计报告（含 [n] 引用标记 + 参考来源 URL 列表）
sources.jsonl     # 与 report 引用一一对应的来源行（fetch 产物，含 content_hash）
snapshots/        # 与 sources.jsonl 对应的真实快照字节（离线可复验）
labels/           # 人工标注（labeler-a.jsonl / labeler-b.jsonl / gold.jsonl）
```

- 来源是**真实网页**（2026-11 抓取，快照冻结，含 sha256）；报告由本会话模型按真实
  AI 报告风格撰写（6 份，2 个域：中文产业报告 ×3、英文技术文档 ×3），刻意包含
  "真实模型会犯的错误"：编造/篡改数字、错引来源、方向反了、期间错、口径丢失、跨源数字冲突。
- 报告里的正确句子同样标注（control），否则测不出误报率。
- `split: dev`。任何对外数字都必须标注为 dev split，不得与公开榜单混用。

## 2. 标注单元与类别

- **单元**：报告里带引用、可核查的事实句（一句一个 claim）。观点、预测、无引用句不评分。
- **类别**（与 `verify.py` 的 verdict 对齐）：
  - `supported`：引用快照里有逐字或近似逐字的同数字/同单位/同期间/同方向/同口径陈述。
  - `partially_supported`：数字在但主体/期间/口径/单位/方向有部分不一致，或引文是模糊匹配。
  - `contradicted`：引文明确给出相反方向/相反数值，且包含该 claim 的数字。
  - `not_found`：被引来源里没有该 claim 的关键数字/陈述（含**错引来源**）。
  - `stale`：证据超过 freshness 窗口（本 dev split 未构造此类，标注协议保留）。
  - `inference`：推断/预测句，不参与评分（标注时仍可写 `inference` 供覆盖统计）。
- **defect** 定义：`expected != supported`。`unsafe_recall` = 缺陷中被判非 supported 的比例。

## 3. 标注协议（双人独立 + 裁决）

1. 两位标注者只看 `report.md` + `snapshots/` + `sources.jsonl`，**不看**核查器输出、不看对方标注。
2. 每行标注：`{"label_id","case_id","sentence","expected_verdict","claim_category","defect_type","reason","annotator","confidence"}`；
   `claim_category ∈ {number, period, direction, citation, scope, statement}`，用于分能力维度看指标
   （`statement` = 无数值定性陈述；当前核查器对这类 claim 的引文定位能力最弱，属已知缺口）。
   `sentence` 必须与报告原文一致（去掉 `[n]` 标记后按空白归一，便于匹配）。
3. 分歧由第三人（或主控）按规则裁决：先看"被引来源是否含 claim 的关键数字"（决定 not_found），
   再看数字是否一致（partially/contradicted），最后看主体/期间/口径（partially）。
4. 报告 `Cohen's kappa`（标签订阅一致率），< 0.6 的类别重标。

## 4. 指标（`vr bench-real`）

| 指标 | 定义 |
|---|---|
| `label_coverage` | 被审计产出的 claim 匹配上的 gold 标注比例（低=抽取/切分有漏） |
| `unsafe_recall` | gold defect 中被判非 supported 的比例（主指标：能不能发现错） |
| `false_alarm_rate` | gold supported 中被判非 supported 的比例（主指标：会不会冤枉） |
| `exact_accuracy` | 与 gold verdict 完全一致的比例 |
| `per_class` | 每类 precision/recall/F1 + 混淆矩阵 |
| `conflict_case_accuracy` | case 级"是否存在跨源冲突"判断正确率 |
| `category_metrics` | 按 `claim_category` 分组的 unsafe_recall / false_alarm_rate / exact_accuracy |
| `kappa` | 两位标注者一致率（数据集质量指标，写进结果） |

门禁（可选）：`--min-unsafe-recall 0.8 --max-false-alarm 0.15`，不达标 rc=1。

## 5. 效力边界（必须随数字一起引用）

- 规模小（6 份报告、约 40 条标注），不是榜单；CI 是 95% 区间很宽。
- 报告由本会话模型撰写（不是第三方真实用户报告），存在作者-模型同源偏差。
- 标注者是 AI（双人独立+裁决），不是人类专家；kappa 只说明内部一致性。
- 快照冻结于 2026-11，来源网站随时会改；复验以快照 sha256 为准。
- 未覆盖：stale、V3 语义层、跨语言大段引用、PDF/docx 报告。
- **已知缺口（首跑暴露，v0.2.9 处理后仍是真值不是标注噪声）**：
  ① ~~字符串表格页会把相邻行的数字定位进引文~~（v0.2.9 已按分支记录块归属修正）；
  ② 无数值定性陈述（statement）因没有锚点数字，`locate_quote` 找不到引文而一律 not_found——**仍未修**；
  ③ ~~跨语言日期（`2024年10月7日` vs `October 7, 2024`）unit/period 归一失败被判 partially~~
     （v0.2.9 已修：中/英/ISO 日期归一 + 月份缩写不切句）。
  剩余 2 个误报都属 ②（跨语言定性陈述），是下一轮的目标能力。

## 6. 如何新增 case

1. 用 `vr fetch`（或任何方式）拿到真实来源，冻结 `sources.jsonl` + `snapshots/`。
2. 写 `report.md`（真实 AI 报告风格，混入 2–4 个真实错误 + 3–5 个 control），跑 `vr audit` 确认可复验。
3. 两位标注者独立标注 → `labels/labeler-a.jsonl`、`labels/labeler-b.jsonl` → 裁决出 `labels/gold.jsonl`。
4. `vr bench-real --cases-dir bench/real/cases` 跑分，结果写进 `bench/real/RESULTS.md`（必须附 dev split 声明与 kappa）。

## 7. 数据集契约（harness 实现要点）

- `content_hash` 与 `util.sha256_bytes()` 均返回 `sha256:<hex>`，**不要二次加前缀**；二次前缀会让
  `verify` 报 `ledger-file-changed` 并把证据级压到 V1。
- **换行归一**：数据集快照一律存 LF，`content_hash` 与 harness 校验都按 LF 归一后的字节计算；这样打包/`git apply`/不同 checkout 的 CRLF 差异不会让快照哈希失配。
- 跑分时 harness 在临时 run 目录内：复制 `snapshots/` 与 `sources.jsonl` → 写 manifest 锚
  （`snapshot_hashes` = {source_id: content_hash}，`sources_sha256` = sha256(sources.jsonl 字节)）→
  再调用 `audit_report(..., allow_fetch=False, llm_mode="none")`；**audit 之后不得改写 sources.jsonl**。
- `snapshot_path` 为相对 run 目录的路径（如 `snapshots/s1.md`）。
- 标注行可含 `claim_category`；`expected_verdict == "inference"` 不参与评分（仅统计）。
