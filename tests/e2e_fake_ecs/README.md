# Local end-to-end course on an emulated AWS

Runs the real Control Plane, Runner, PostgreSQL and Temporal through
Plan -> approval -> Grant -> Runner. STS/ECS (`fake_aws.py`) and Datadog
(`fake_datadog.py`) are fakes: this is **not** evidence about IAM, real ECS,
Datadog or CloudTrail, and does not replace
[the staging acceptance](../../docs/runbooks/ecs-staging-acceptance.md).

Requirements: Docker Desktop (`host.docker.internal`), Go, Python 3, OpenSSL 3+,
and a local copy of `public.ecr.aws/lambda/python:3.14` (the script never pulls
it). Ports 4577, 5432, 7233 and 8080 must be free. Development keys are generated
per run and deleted afterwards; the compose project `themisy-e2e` is removed.

```bash
python3 tests/e2e_fake_ecs/run.py --scenario good --out /tmp/e2e-good
python3 tests/e2e_fake_ecs/run.py --scenario unhealthy --out /tmp/e2e-unhealthy
python3 tests/e2e_fake_ecs/run.py --scenario metric-fail --out /tmp/e2e-fail
```

The Runner and `planmanifest -watch` start before the release, so every Write
Grant is delivered before its manifest exists (ADR-0028).

The script prints what happened; it is a recorded course, not a pass/fail test.
The observation window is shortened to 1 minute.
