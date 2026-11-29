# Release gate (CI / host) — `vr gate`

`vr audit` answers "does this report hold up"; `vr gate` answers "**can this change ship / be published**".
The latter is a different question: historical issues already in the repository should not keep CI permanently red, so the gate supports
an **incremental baseline** (it blocks only new or worsened issues).

## 1. Exit codes and modes

| rc | Meaning |
|---|---|
| 0 | Publishing allowed (or, under `--mode warn`, warnings only) |
| 1 | Blocked (new/worsened issues, or absolute thresholds not met) |
| 2 | Cannot evaluate (run directory/ledger/baseline missing or corrupt) — **never passed silently** |

Three modes: `block` (default, rc reflects the conclusion), `warn` (always rc=0, prints warnings only; good for observing before enforcing),
`host` (outputs **a single line of JSON** for the host agent to decide whether publishing is allowed).

## 2. Config files (profiles)

`config/gates/<name>.json`:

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

| profile | Use | max_unsafe_ratio | Notes |
|---|---|---|---|
| `research` | Default for research reports | 0.30 | A few unverified items are allowed, but conflicts/uncited/V1 support are blocked |
| `due-diligence` | Investment/due diligence | 0.15 | Unverified ratio capped at 15% |
| `compliance` | Compliance/external publishing | 0.00 | Nothing unverified/conflicting/uncited passes |

The built-in defaults equal the file values; a missing file degrades instead of erroring (fail-closed applies only to missing data).

## 3. Incremental baseline (the key to CI adoption)

```bash
# Main branch: after auditing a report, record the baseline (compact JSON: fingerprint+verdict+evidence level per claim)
vr gate --run runs/2026-xx-main --write-baseline .github/audit-baseline.json --mode warn

# PR: after the same report changes, block only "new issues / regressions"
vr gate --run runs/2026-xx-pr --baseline .github/audit-baseline.json
```

- Matching rule: identical fingerprint after stripping citation markers/whitespace from the claim text → the same assertion; a rewrite (similarity ≥0.9) also counts as the same assertion.
- **Blocking**: newly added unsafe claims, worsened verdicts (supported→partially/not_found/contradicted), evidence-level drops,
  new uncited items, an increased conflict count.
- **Warn only**: inherited issues, resolved ones, and improvements other than evidence-level drops.
- `--strict`: enforce absolute thresholds even when a baseline is given (good for the final check on a release branch).
- Baseline update policy: **update the baseline only on the main branch**; do not write the baseline in a PR (otherwise the PR would write its own issues into the baseline).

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

See [`examples/ci/audit-gate.yml`](../examples/ci/audit-gate.yml) for the full template.
Note: the exit code of `vr audit` reflects **the report's conclusion**, not "whether this change is acceptable"; so in CI catch it with `|| true`
and let `vr gate` decide whether the PR goes red.

## 5. pre-commit (local blocking)

`entry` needs an already-audited run directory, so pass it through an environment variable:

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

## 6. Host gate (Cherry Studio / Claude / DSH)

The host calls this before the "publish/deliver report" action:

```bash
vr gate --run "$RUN" --profile compliance --mode host
# {"allow_publish": false, "blocking": ["cross-source conflicts: 1"], "evidence_hint": "vr evidence export ..."}
```

The host must **read the return value**: when `allow_publish=false` it must not send the report, and it must show `blocking` and the evidence-pack command.
SKILL.md already records this step as a hard rule (not a suggestion).

## 7. Local CI preflight (run before wiring up real Actions)

```bash
vr ci-preflight --json      # template structure + end-to-end simulation (baseline→incremental pass→new issue blocked→host JSON)
```

No remote/credentials needed; it runs the same decision path as the workflow (audit artifacts → gate → host JSON)
and covers: `action.yml` structure, key workflow steps, profile JSON, and the presence of evidence/ledger artifacts.
Returns 0=READY, 1=not ready, 2=cannot evaluate. It should be READY before the first real GitHub Actions run.

## 8. Known limitations

- The gate depends on "audit first to produce a run directory"; the audit itself needs network access to fetch sources (the first time); the gate itself is fully offline.
- Claim matching is text similarity: a large rewrite is treated as a "new claim" and blocked (better to over-block than to let something through).
- `unsafe_ratio` counts `partially_supported` as unverified as well — tune thresholds per profile, and do not raise thresholds just to pass the gate.
- The baseline file records claim text (which includes report content); make sure there is no sensitive information before committing it to the repository.
