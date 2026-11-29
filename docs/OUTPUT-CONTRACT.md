# Output contract (`--json`, exit codes, diagnostic streams)

Since v0.3.2, output is split into three explicit channels (`scripts/ui.py`; the guard tests in
`tests/test_ui_contract.py` run in CI):

| Channel | Function | Stream | Rule |
|---|---|---|---|
| Machine data | `ui.data(payload)` | **stdout** | Under `--json`, stdout **must contain exactly one JSON document**, with no human-readable text mixed in |
| Human results | `ui.out(text)` | stdout | Reports/summaries in the default mode |
| Diagnostics | `ui.info` / `ui.warn` / `ui.error` / `ui.debug` | **stderr** | Progress can be silenced with `VR_QUIET=1`; warn/error are never silenced; `VR_VERBOSE=1` enables debug |

**Contract**:
1. For a `--json` command, stdout = a single parseable JSON document; every human-readable warning goes to stderr (hosts/scripts can safely call `json.loads(stdout)`).
2. Exit-code semantics are unchanged: 0 normal / 1 conclusion not passing (or blocked by the release gate) / 2 cannot evaluate.
3. The default output of existing commands is **byte-for-byte unchanged** (verified byte by byte by `vr-audit/behavior_snapshot.py`).
4. `ui.log_event(run_dir, event, **fields)` may optionally write `run/logs/ui.ndjson` (best-effort; a failure does not affect the audit).

**Migrated**: `gate.py`, `ci_preflight.py` (the new tools follow the contract directly). The 180 `print` calls in older modules are still being migrated;
the unmigrated modules are covered by guard tests (at minimum guaranteeing that stdout stays clean for `--json` commands).

**Host guidance**: parse `--json` output; treat stderr as logs; use `VR_QUIET=1` to suppress progress noise.
