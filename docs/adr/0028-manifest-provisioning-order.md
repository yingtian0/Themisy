# ADR 0028: Let a Write Grant wait for its independently signed manifest

- Status: Proposed; implementation available, independent review pending
- Date: 2026-12-11, implemented 2026-12-12
- Scope: #11 acceptance; refines the provisioning order of ADR-0009 and ADR-0011

## Problem

`planmanifest` signs an operation only once its step is dispatchable:
`EXECUTING` for deploy, `ROLLING_BACK` for rollback (`authorizedStep`). A
rollback manifest additionally binds the succeeded source Grant. The workflow
persists that state and issues the Grant in the next activity, so the Grant can
reach the Runner before the manifest can exist.

Before this decision the Runner then refused before reserving or writing. The transport deliberately
reports a local refusal as `UNKNOWN`, because one Runner cannot prove that no
other executed the Grant. `UNKNOWN` is not redelivered, so a manifest that
arrives moments later does not help and the step stays `EXECUTING` or
`ROLLING_BACK`.

The runbook says to provision all operations before issuing Grants, but no state
exists in which that can be done. The emulated course hid this for deploy by
starting the Runner after signing, and needed an operator freeze for rollback.
With the Runner started first (2026-12-11, local run with an empty manifest
bundle), the deploy Grant was refused 13 ms after issue, no provider call was
made and the step stayed `EXECUTING`.

## Constraints

- A missing, invalid or mismatching manifest means zero writes.
- The Grant dispatcher never holds the manifest key; a manifest is never derived
  from a Grant.
- No retry of a refused or `UNKNOWN` operation, and no longer Grant, Plan,
  approval or rollback lifetime.
- The rollback binding of ADR-0011 stays unchanged.

## Decision

Treat "no manifest yet" as not ready rather than refused.

1. Only for `release.deploy` and `release.rollback`, after Grant signature,
   issuer, audience and expiry verification, and before any reservation: if the
   store holds **no** manifest for `(tenant, group, run, step, capability)`, the
   Runner reports nothing and reloads the manifest file at a short interval.
2. It renews its delivery lease with the existing acknowledgement endpoint, so
   another replica does not take the Grant while it waits.
3. The wait ends at the Grant's `expires_at`, which is already capped by Plan,
   approval and compensation deadlines. Then it refuses as today with a new
   reason code `MANIFEST_NOT_PROVISIONED`.
4. A well-formed empty bundle, or one holding only expired entries, counts as
   not yet provisioned. Expired entries are skipped after their signature is
   checked. A manifest that exists and mismatches, an unreadable or malformed
   file, or an invalid signature is refused at once as before.
5. Draining, freezing or heartbeat loss ends the wait without a write and
   without a report; the Grant is redelivered while it is still valid.
6. A Grant already recorded in the Journal never waits and replays its record.
7. When the manifest appears, execution starts from the beginning: every
   existing check runs, and the Journal still permits one dispatch.

No protocol, signature, persistence or workflow-history change is required.

Manifests are signed **automatically** by `planmanifest -watch` on the
customer's approval side. It signs each dispatchable operation of one tenant and
Runner group once, at one revision, and atomically replaces the file. A rollback
window must cover the source deployment, the observation window and the signing
delay.

## Consequences and safety

- Writes still require the same independently signed manifest. The change only
  delays a refusal.
- Automatic signing is not human review. `planmanifest` reads the Control Plane
  database, so it does not protect against someone who can write that state; it
  protects against a compromised Grant signing path only.
- An emptied manifest file no longer blocks deliveries for manifests already
  pinned. Use freeze to stop writes.
- The Runner processes one Grant at a time, so a waiting Grant delays others on
  that replica, including observations. Single-replica groups can be held for up
  to the Grant lifetime.
- The signer keeps its entries in the output file. If the file is lost while
  operations are open, re-signing needs a higher revision.
- One signer instance owns a file; its availability is now required for writes.
- Each lease renewal writes an audit event; the default interval is a quarter of
  the default two-minute lease.

## Alternatives

- **B. Hold the Grant until the signer reports readiness.** A new step state and
  a non-authoritative readiness signal; the Grant lifetime starts afterwards and
  operators can see what is pending. Supports human review within Plan and
  approval lifetimes, but changes the API and workflow history.
- **C. Sign before the step is dispatchable.** Rollback could be signed during
  `VERIFYING`, since the source binding already exists. That lets a compromised
  dispatcher roll back a healthy release, and a fast failure still races. For
  deploy there is no earlier window when no approval is required.
- **D. Operator freeze around each write.** The current workaround. It depends
  on a person noticing in time and is not a product behaviour.

## Verification

Local tests cover publication after delivery, expiry without publication, freeze
during the wait, expired and empty bundles, and the signer following deploy and
rollback state. The emulated course runs with the Runner and signer started
before the release and without an operator freeze.

Still required before acceptance: two replicas with lease expiry during the wait,
disconnection during the wait, KMS signing in watch mode, and real AWS staging.
