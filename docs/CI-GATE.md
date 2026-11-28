# 发布门禁（CI / 宿主）— `vr gate`

`vr audit` 回答"这份报告是否站得住"；`vr gate` 回答"**这次改动能不能上线/发布**"。
后者是一个不同的问题：仓库里已有的历史问题不应该让 CI 永远红，所以门禁支持
**增量基线**（只拦新增/变差的问题）。

## 1. 退出码与模式

| rc | 含义 |
|---|---|
| 0 | 允许发布（或 `--mode warn` 下只告警） |
| 1 | 阻止（出现新的/变差的问题，或绝对阈值不达标） |
| 2 | 无法评估（run 目录/账本/基线缺失或损坏）——**不会静默放行** |

三种模式：`block`（默认，rc 反映结论）、`warn`（永远 rc=0，只打印告警，适合先上线观察）、
`host`（输出**一行 JSON**，宿主 agent 用它决定是否允许发布）。

## 2. 配置文件（profiles）

`config/gates/<name>.json`：

```json
{
  "mode": "block",
  "block_on_conflict": true,
  "require_cited": true,
  "min_evidence_level": "V2",
  "max_unsafe_ratio": 0.30,
  "max_uncited": 0
}
```

| profile | 适用 | max_unsafe_ratio | 说明 |
|---|---|---|---|
| `research` | 研究报告默认 | 0.30 | 允许少量未证实项，但冲突/未引用/V1 支撑要拦 |
| `due-diligence` | 投资/尽调 | 0.15 | 未证实比例压到 15% 以内 |
| `compliance` | 合规/对外发布 | 0.00 | 任何未证实/冲突/未引用都不放行 |

内置默认值与文件同值，文件丢失时降级而不是报错（fail-closed 只对数据缺失）。

## 3. 增量基线（能进 CI 的关键）

```bash
# 主分支：审完一份报告后，记录基线（紧凑 JSON：每条 claim 的指纹+verdict+证据级）
vr gate --run runs/2026-xx-main --write-baseline .github/audit-baseline.json --mode warn

# PR：同一份报告改动后，只拦"新增问题 / 回归"
vr gate --run runs/2026-xx-pr --baseline .github/audit-baseline.json
```

- 匹配规则：claim 文本去引用标记/空白后指纹相同 → 同一断言；改写过（相似度 ≥0.9）也算同一断言。
- **阻断**：新增的 unsafe claim、verdict 变差（supported→partially/not_found/contradicted）、证据级下降、
  新增未引用、冲突数增加。
- **只告警**：历史遗留问题（inherited）、已解决（resolved）、证据级下降以外的改进。
- `--strict`：即使给了基线，也强制绝对阈值（适合发布分支的最终检查）。
- 基线更新策略：**只在主分支更新基线**，PR 里不要写基线（否则 PR 会把自己的问题写进基线）。

## 4. GitHub Actions

```yaml
- run: |
    vr audit --report reports/current.md --root runs --llm none || true
    RUN=$(ls -dt runs/*/ | head -1)
    echo "RUN=$RUN" >> "$GITHUB_ENV"
- uses: ./.github/actions/audit-gate
  with:
    run-dir: ${{ env.RUN }}
    profile: research
    baseline: .github/audit-baseline.json
```

完整模板见 [`examples/ci/audit-gate.yml`](../examples/ci/audit-gate.yml)。
注意：`vr audit` 的退出码是**报告结论**，不是"这次改动合不合格"；所以 CI 里用 `|| true`
接住它，再由 `vr gate` 决定 PR 是否红灯。

## 5. pre-commit（本地拦截）

`entry` 需要一个已审计的 run 目录，所以用环境变量传：

```yaml
# .pre-commit-config.yaml
- repo: local
  hooks:
    - id: veriresearch-gate
      name: VeriResearch release gate (warn mode)
      entry: bash -c 'vr gate --run "${VR_RUN_DIR:?run vr audit first and set VR_RUN_DIR}" --mode warn'
      language: system
      pass_filenames: false
```

## 6. 宿主门禁（Cherry Studio / Claude / DSH）

宿主在"发布/交付报告"动作前调用：

```bash
vr gate --run "$RUN" --profile compliance --mode host
# {"allow_publish": false, "blocking": ["cross-source conflicts: 1"], "evidence_hint": "vr evidence export ..."}
```

宿主必须**读返回值**：`allow_publish=false` 时不得把报告发出，并展示 `blocking` 与证据包命令。
SKILL.md 已把这一步写成硬规则（不是建议）。

## 7. 本地 CI 预检（第一次接真实 Actions 前先跑）

```bash
vr ci-preflight --json      # 模板结构 + 端到端模拟（基线→增量通过→新问题阻断→host JSON）
```

不需要远端/凭据；它执行与 workflow 相同的决策路径（audit 产物 → gate → host JSON），
覆盖：`action.yml` 结构、workflow 关键步骤、profile JSON、证据/账本产物存在性。
返回 0=READY，1=未就绪，2=无法评估。第一次真实 GitHub Actions 运行前应先 READY。

## 8. 已知限制

- 门禁依赖"先 audit 出 run 目录"；审计本身要联网抓来源（首次），门禁本身完全离线。
- claim 匹配是文本相似度：大段改写会被当作"新 claim"而拦截（宁可误拦，不可漏放）。
- `unsafe_ratio` 把 `partially_supported` 也算未证实——按 profile 调阈值，不要为了过门禁把阈值调高。
- 基线文件记录 claim 文本（含报告内容），提交到仓库前请确认没有敏感信息。
