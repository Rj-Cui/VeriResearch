# 输出契约（`--json`、退出码、诊断流）

从 v0.3.2 起，输出分成三条明确通道（`scripts/ui.py`，守护测试
`tests/test_ui_contract.py` 会在 CI 里跑）：

| 通道 | 函数 | 流 | 规则 |
|---|---|---|---|
| 机器数据 | `ui.data(payload)` | **stdout** | `--json` 模式下 stdout **只能有一个 JSON 文档**，不夹任何人类文字 |
| 人类结果 | `ui.out(text)` | stdout | 默认模式下的报告/摘要 |
| 诊断 | `ui.info` / `ui.warn` / `ui.error` / `ui.debug` | **stderr** | 进度可被 `VR_QUIET=1` 静音；warn/error 永不静音；`VR_VERBOSE=1` 开 debug |

**契约**：
1. `--json` 命令的 stdout = 单个可解析 JSON；人类可读警告一律 stderr（宿主/脚本可安全 `json.loads(stdout)`）。
2. 退出码语义不变：0 正常 / 1 结论不通过（或门禁阻止）/ 2 无法评估。
3. 现有命令的默认输出**字节不变**（`vr-audit/behavior_snapshot.py` 逐字节验证）。
4. `ui.log_event(run_dir, event, **fields)` 可选写 `run/logs/ui.ndjson`（best-effort，失败不影响审计）。

**已迁移**：`gate.py`、`ci_preflight.py`（新工具直接走契约）。旧模块的 180 处 `print` 仍在逐步迁移；
未迁移的模块已由守护测试兜底（至少保证 `--json` 命令 stdout 纯净）。

**宿主建议**：解析 `--json` 输出；把 stderr 当日志；用 `VR_QUIET=1` 抑制进度噪音。
