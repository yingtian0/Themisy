# Shared Runner journal and independent plan manifests

## Trust and storage boundaries

All replicas in a tenant/Runner group use the same customer-managed PostgreSQL
database. Runner connections explicitly select only the `themisy_runner` schema;
they never fall back to `public.runner_journal`. Control Plane migrations and
Runner migrations are separate. Memory is development-only.

Run `go run ./cmd/runner -config <runner.yaml> -migrate-journal` with a migration
identity before starting runtime replicas. Apply `deploy/runner-journal-role.sql`
as schema owner and grant that NOLOGIN role to the workload's login. Runtime
must not own tables or inherit the migration role. Use TLS with certificate and
hostname verification (`sslmode=verify-full`) outside isolated local tests.

## Grant signing key rotation and revocation

Production config uses `control_plane.trust_bundle_file`; the legacy
`trust_key_id` / `trust_key_file` pair is development-only. Keep the bundle
in a customer-controlled, read-only mounted directory. The Grant dispatcher
and request submitters must not be able to replace it. Protect the provisioner
identity, deployment review, host permissions, and backup history.

The [Grant trust bundle format](../protocols/grant-trust-bundle.md) binds one
issuer and tenant and expires. The Runner reads and validates the file for
every Grant verification, with no cached-key fallback. For rotation, provision
the new public key under a new ID while retaining the old ID only for the
planned overlap. Then replace the bundle atomically with the old entry marked
`revoked` or removed. Use a temp file in the same protected directory followed
by an atomic rename. Confirm the new bundle is visible on every replica before
issuing Grants under the new key. A missing, malformed, stale, or wrongly bound
bundle stops new Grant verification and therefore new writes.

Set bundle expiry to match the customer's distribution cadence, with margin
for delayed rollout. An expired bundle does not silently fall back to the prior
version. Local file replacement does not prevent an administrator restoring an
old bundle; retain deployment audit history and investigate unexpected
rollback. This mechanism only covers Action Grant keys. OIDC/JWKS and Policy
Bundle keys have separate owners.

Existing installations using `public.runner_journal` must stop every Runner and
copy ALL journal rows and append-only audit events into the new schema before
starting any replica. Preserve nonce, idempotency key, state_version, owner and
terminal results. Never start with an empty journal for a previously active
Runner group. Take and verify a backup first; migration is deliberately not an
automatic destructive move of Control Plane data.

## Recovery semantics

1. Commit nonce/idempotency reservation and its audit before obtaining credentials.
2. Commit DISPATCHED intent using state_version before invoking the provider.
3. Never transfer write authority because a delivery/recovery lease expired.
4. Claim read-only recovery using row locks, SKIP LOCKED and a version increment.
   A claim fences an original RESERVED writer before dispatch. Claims do not
   authorize writes. A slow expired claimant cannot commit over a newer claim.
5. Reconcile the external runtime. Absent, ambiguous or failed observations stay
   UNKNOWN with an audit event; absence never authorizes another UpdateService.
6. Report saved results through the authenticated `/v1/runner/grants/{id}/reconcile`
   route. It compares the canonical request hash and run/step against the Control
   Plane dispatch. A replacement peer in the same tenant/group can report after
   the original Grant expired, without persisting delivery tokens in the journal.
7. Record successful reporting durably. Lost ACKs are retried idempotently. A
   conflicting terminal Control Plane result stays unchanged and is audited.

The external provider is not transactionally coupled to PostgreSQL: the guarantee
is at-most-once dispatch, not exactly-once successful execution. A crash before
the provider receives the request can leave an action unresolved indefinitely.
Operators must not delete reservations to retry; investigate and explicitly
authorize a new action. Runtime health and signed Result/Evidence remain #9 scope.

## Independently approved manifests

Configure `manifests.file`, `issuer`, `trust_key_id` and `trust_key_file` on the
Runner. Use an approval-authority key that the Grant dispatcher cannot use.
Create a signed manifest from durable approved run/step state with:

```sh
go run ./cmd/planmanifest -run RUN_ID -step SERVICE -revision 1 \
  -issuer https://approvals.example -kms-key-id APPROVAL_KMS_KEY
```

The command reads `THEMISY_DATABASE_URL` and emits a JSON array to stdout. Deliver
that file through the customer-controlled configuration/approval deployment
path, using atomic file replacement. A protected local development key is an
explicit alternative, not the production default. Do not obtain the manifest
from an Action Grant, and do not give the Grant dispatcher the provisioning key.

The Runner verifies version, canonical signature, issuer, tenant/group and time
window, then pins the manifest in PostgreSQL. Every execution checks its Plan,
Contract, Profile, Policy, Evidence, target, action and approval references.
The file is refreshed before accepting each delivery; file errors fail closed.
Expired entries and an empty list are not errors.
Shared stored payloads are signature- and expiry-checked on read, not blindly
trusted because they came from a database.

### Automatic signing

A Write Grant can arrive before its manifest can exist, so run one signer per
tenant and Runner group on the approval side
([ADR-0028](../adr/0028-manifest-provisioning-order.md)):

```sh
go run ./cmd/planmanifest -watch -tenant TENANT -runner-group GROUP \
  -issuer https://approvals.example -kms-key-id APPROVAL_KMS_KEY \
  -out /path/to/manifests.json
```

It signs every deploy or rollback that approved state makes dispatchable, once,
and replaces the file atomically. The Runner waits for a missing manifest until
the Grant expires, then reports `MANIFEST_NOT_PROVISIONED`. This is automatic
signing of durable state, not human review. Keep the output on durable storage:
if it is lost while operations are open, restart with a higher `-revision`.
Monitor the signer; without it no new write happens.

Increment the revision for a changed plan. Provision all steps/operations at the
new revision before issuing new Grants. Activation of any higher revision makes
all old-revision manifests inaccessible for new execution; old manifests cannot
be reinstalled. Same-revision changes are rejected. Keep only the latest revision
for each run in the provisioned file. Rollback is a separately approved typed
operation, including its original external execution ID.

This establishes independent pinning, not independent proof that CI or human
identity claims are true. Authoritative fact collection and IdP roles remain
#13/#12. The existing approved-state source must be protected accordingly.

## Operations and disaster recovery

- Monitor UNKNOWN age, recovery claims, reporting backlog, DB availability,
  conflicts, rejected manifest revisions and manifest expiry.
- Rotate DB credentials via workload secret delivery and restart pools/replicas;
  a failed reconnect must pause writes, not select memory storage.
- Back up the entire Runner schema (journal, revisions, manifests and audit)
  with pg_dump and retain WAL/PITR according to the customer's recovery policy.
- Restore into an isolated database and verify uniqueness and revision fences
  before reconnecting any Runner. A stale backup cannot prove that writes after
  its snapshot did not happen. Freeze all replicas, recover WAL to the agreed
  point and reconcile provider/Control Plane history; do not automatically resume.
- Apply migrations once with the migration role while replicas are drained;
  migrations use a transaction and advisory lock. Do not drop journal columns or
  reset uniqueness to work around a failed migration.
- Roll out the same trust configuration to all replicas before activating new
  manifests. Expired/missing approval material means zero new writes.

For the local operational drill, run `make verify-runner-journal-backup-restore`
with Go and Docker. The existing pg_dump/pg_restore script now creates a fresh
PostgreSQL container with tmpfs storage and loopback-only port, then allocates
isolated fixture/restore databases. It does not connect to or modify the normal
Compose database and ignores caller database addresses.

Before backup, the real Runner migration/store APIs save SUCCEEDED and UNKNOWN
Journal results, two signed Manifest revisions, the current revision fence, audit
records and a reported-version marker. After restore, the drill compares every
stored row/payload and reads through the actual Runner store. Both previously
used nonce and idempotency keys must still return the old record with no fresh
reservation or audit mutation. The original new-probe uniqueness check remains
inside a rolled-back transaction.

Schema-only restoration, missing Journal data and matching empty source/restore
are explicit negative controls. Only the expected data-mismatch/precondition
failure counts as rejection; connection, migration or tool errors fail the drill.
Cleanup tracks successful temporary database creations and the newly allocated
container ID; no pre-existing container, database or volume is removed. A failure
keeps synthetic diagnostics and dumps in a printed temporary directory.

This proves local full-data recovery for the seeded snapshot, not production
restore readiness. A real restore still requires the customer's isolated target,
WAL/PITR recovery point and reconciliation of writes after the snapshot before
any Runner resumes. No AWS or customer database is used by this drill.

## Verification

`make test-integration` runs real PostgreSQL/Temporal tests plus separate-process
Runner contention/crash tests. The provider side of these fault tests is a
durable counting test adapter, not live AWS. Dedicated AWS staging/IAM evidence
is still tracked by #11; do not describe these tests as a live ECS deployment.
