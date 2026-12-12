# Verification record, 2026-11-14 to 2026-12-11

Three different evidence levels. A lower level never closes a higher-level gate;
#6, #7, #11 and #13 stay open.

## 1. Local tests (no AWS)

The commit hashes in the `environment.txt` files are those that were tested.
DCO sign-off later rewrote them without changing any file (identical Git trees):
`b12a35f` is now `4fbc017`, and `95e7701` is now `78db583`.

Commit `b12a35fb06e0ba0e2b53c0c3dc72abb20d742b64`. All 12 make targets in
[tests/results.tsv](tests/results.tsv) exited 0
([environment](tests/environment.txt)). An uncached `go test -count=1 ./...`
reported 1247 passing test results, none failed or skipped. Full logs are kept
outside the repository. `test-localstack-sts` was not run.

After the observation fix, commit `95e7701c5fc4d8ab377f07356149cb014d65ddc7`
passed the same targets ([results](tests-after-fix/results.tsv),
[environment](tests-after-fix/environment.txt)) and 1248 uncached test results.

## 2. Emulated AWS and Datadog

Real Control Plane, Runner, PostgreSQL and Temporal with
[tests/e2e_fake_ecs](../../../tests/e2e_fake_ecs/README.md). Development keys,
header identity and synthetic Context.

| Course | Result | UpdateService |
|---|---|---|
| [success](emulated/success/) | Self-approval refused; release `SUCCEEDED` after signed observation | 1 (deploy role) |
| [unhealthy-image](emulated/unhealthy-image/) | Deploy `UNKNOWN`, repeated read-only reconciliation, no rollback; run did not finish | 1 |
| [metric-fail](emulated/metric-fail/) | Verification `FAIL`; rollback Grant refused (`HASH_MISMATCH`); step stayed `ROLLING_BACK` | 1 |
| [metric-fail-held-rollback](emulated/metric-fail-held-rollback/) | Rollback executed with the rollback role; run ended `ESCALATED` | 2 (deploy, rollback) |
| [rollback-recovered](emulated/rollback-recovered/) | After the fix: verification `FAIL`, held rollback, rollback observed `PASS`; step `ROLLED_BACK`, run `FAILED` | 2 (deploy, rollback) |

The four courses above it were recorded before the fix.
`unhealthy-image` was recorded with an earlier script revision (5 minute window,
no fake Datadog).

### Findings

1. **Fixed** (`a209c94`): after a successful rollback no observation could be
   requested. The verify Grant copied its source including the compensation
   permission, which signing rejects, so the run ended `ESCALATED`. Regression
   test: `TestSignedObservationFlowVerifiesCompensatedRollback`.
2. **Open:** a Write Grant is dispatched as soon as its step becomes
   dispatchable, while its signed manifest can only be produced from that state.
   For rollback, without holding the Runner (operator freeze) the Grant is
   refused and the step stays `ROLLING_BACK`. Deploy has the same ordering: the
   courses above started the Runner after signing; a local run with the Runner
   started first refused the Grant with no provider call and left the step
   `EXECUTING`. This needs a design decision.
   Addressed afterwards by [ADR-0028](../../adr/0028-manifest-provisioning-order.md);
   see the [2026-12-12 record](../evidence-2026-12-12/README.md).
3. **Open, minor:** a manifest load failure is reported by the Runner transport
   as `INVALID_GRANT_SIGNATURE`.

## 3. Real AWS, single staging account (2026-11-14, partial)

- Read-only preflight and IAM policy simulation: PASS.
- `ecs:UpdateService` called directly with the CI and Agent roles: both
  `AccessDenied` (CloudTrail event ids `593f7e28-a91f-4804-8829-15c3f3d598fe`,
  `c9eb4725-c91c-4284-9cdb-b2f66dec8447`).
- Read-only verify role: four reads allowed, `UpdateService`/`PassRole` denied
  in simulation.
- Not run: any Runner-driven deploy or rollback, Grant tamper/expiry/revocation,
  allowlist refusal, failure and concurrency course, IAM Access Analyzer.
- A single account gives IAM-only isolation.
