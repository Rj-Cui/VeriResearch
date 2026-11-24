# 核查样例：一份埋了错误的 AI 报告

`bad-report.md` 是一份**故意埋错**的报告，用真实来源（国家新闻出版署 / 中国作家网 / 中新网）
写正文，错误是人工植入的。用它演示 VeriResearch 能查出什么、查不出什么。

```bash
vr audit --report examples/market-research/bad-report.md
# 或
python scripts/run.py audit --report examples/market-research/bad-report.md
```

## 埋了什么错，查出了什么

| Claim | 报告里写的 | 真相 | VeriResearch 判定 |
|---|---|---|---|
| c1 | 2024 年营收 495.50 亿元，同比 +29.37% `[1]` | 与 [1] 完全一致 | `supported` / V2，引文原样截取 |
| c2 | 2024 年营收约 440 亿元 `[2]` | 与 [2] 一致 | `supported` / V2 |
| **c3** | 2024 年营收 **512.8 亿元** `[3]` | 三个来源都没有这个数 | **`not_found`** →「所引来源中找不到该数字（疑似编造或串号）」 |
| **c4** | 用户规模 6.38 亿人（**没有引用**） | 数字确实在 [1] 里 | `supported`，但标「报告没有引用，建议补引用」 |
| **c5** | IP 改编量 83250 部，标了 `[3]` | 数字实际在 `[1]`（s1） | **`not_found` + 张冠李戴：报告标 s3，数字实际在 s1** |
| c6 | IP 改编市场 2985.6 亿元 `[3]` | 与 [3] 一致 | `supported` / V2 |
| **c7** | 营业收入**同比**下降 29.37% `[1]` | 来源写的是**增长** 29.37% | **`contradicted`** →「与来源说法相反（方向/否定冲突）」 |
| c8 | 出海市场超过 50 亿元 `[3]` | 与 [3] 一致 | `supported` / V2 |

跨来源冲突另报一组：

```
网络文学营收（2024，差异 11.2%）：495.5（s1）；440（s2）
→ 结论不是「谁对谁错」，而是报告必须并列说明统计口径
```

## 期望输出

- 完整报告：`audit-example.md`
- 冲突清单：`conflicts-example.md`
- 机器可读：运行后见 `runs/<id>/outputs/audit.json`
- 逐条证据：`runs/<id>/claims/claims.verified.jsonl`
- 快照：`runs/<id>/snapshots/s1.md` … （带 sha256，可离线复核）

控制台摘要应为：

```
claims 8 / passed 5 / weak 0 / failed 3 / uncited 0 / mismatched 1 / conflicts 1 / same-period groups 0
```

退出码为 `1`（发现问题），可直接用作发布前门禁。

## 它查不出什么（故意保留的）

- c9（最后一句「我们认为未来三年…」）是推断，不是事实，被跳过；
- 论证是否充分、来源本身是否权威、统计口径是否正确，**不在**确定性核查范围内；
- 需要语义判断的问题（例如「这句话真的支撑这份结论吗」）要另跑独立 LLM 复核：

  ```bash
  python scripts/llm_verify.py --run runs/<id> --provider command --command '<your-cli>'
  ```

