# Architecture Decision Records

Architecture Decision Records (ADRs) capture decisions that materially affect Trust Boundaries, public contracts, durable state, identity, policy, credentials, cryptography, or operations.

## Index

| ADR | Status | Decision |
|---|---|---|
| [0001](0001-themisy-agent-operations-control-layer.md) | Accepted | Build an Agent Operations Control Layer, not an AI-specific deploy tool |
| [0002](0002-temporal-workflow-engine.md) | Accepted | Use Temporal as the durable workflow engine |
| [0003](0003-opa-policy-engine.md) | Accepted | Use OPA with Control Plane evaluation and final Runner enforcement |
| [0004](0004-customer-environment-runner.md) | Accepted | Keep credentials and final write enforcement in a customer-hosted Runner |
| [0005](0005-postgresql-and-audit-state.md) | Accepted | Use PostgreSQL for durable application state and projections, with append-only audit history |
| [0006](0006-action-grant-and-identity-signatures.md) | Accepted | Canonical Ed25519 Action Grant and Policy Bundle signatures with verified OIDC JWS subjects |
| [0007](0007-first-deployment-adapter.md) | Accepted | Use a locally allow-listed GitHub Actions workflow as the first typed deployment adapter |
| [0008](0008-runner-grant-transport-and-ecs.md) | Accepted | Dispatch signed grants over an outbound Runner channel and resolve ECS targets locally |
| [0009](0009-shared-postgresql-runner-journal.md) | Accepted | Share a customer-environment PostgreSQL journal across Runner replicas |
| [0010](0010-final-operation-policy-at-grant-issuance.md) | Proposed | Evaluate and atomically commit final operation policy at Grant issuance |
| [0011](0011-authorization-and-compensation-lifetimes.md) | Proposed | Separate review freshness, short execution Grants and bounded compensation permission |
| [0012](0012-control-plane-workflow-coordinator.md) | Proposed | Coordinate Control Plane workflow reservations, write admission, and circuit state in shared PostgreSQL |
| [0013](0013-local-policy-candidate-catalog.md) | Proposed | Retain verified signed candidates in an opt-in local hash-addressed cache without activation authority |
| [0014](0014-oidc-api-principal-resolution.md) | Proposed | Resolve existing API identity hooks from tenant-bound verified OIDC group mappings |
| [0015](0015-ci-only-context-snapshots.md) | Proposed | Collect immutable CI-only observations without trusting imported JSON as source evidence |
| [0016](0016-tenant-bound-oidc-read-api.md) | Proposed | Compose an audited tenant-bound OIDC summary API with no command routes |
| [0017](0017-dependency-health-observations.md) | Proposed | Collect typed read-only dependency health observations without granting execution authority |
| [0018](0018-pinned-metadata-source-observations.md) | Proposed | Collect pinned Contract/Profile source provenance with immutable audited snapshots |
| [0019](0019-operator-pinned-grant-trust-bundle.md) | Proposed | Optionally pin exact Grant trust bundle bytes in operator configuration |
| [0020](0020-policy-shadow-observation-audit.md) | Proposed | Durably audit read-only Policy shadow comparisons without activation authority |
| [0021](0021-ecs-task-definition-preflight.md) | Proposed | Verify registered task-definition image content before ECS writes |
| [0022](0022-separate-runtime-observation-audit.md) | Proposed | Record read-only ECS runtime observations separately from metric Evidence |
| [0023](0023-audited-source-context-composition.md) | Proposed | Compose covered trusted source observations with scope and expiry binding |

| [0024](0024-source-bound-runtime-verification.md) | Proposed | Connect source-bound read-only Runner verification and signed runtime/health receipts |

- [0025: Production identity Directory](0025-production-identity-directory.md) — Proposed

- [0026: Signed Policy distribution](0026-signed-policy-distribution.md) — Proposed

- [0027: Signed source admission](0027-signed-source-admission.md) — Proposed

- [0028: Manifest provisioning order](0028-manifest-provisioning-order.md) — Proposed

## Process

1. Copy the structure of an existing ADR and assign the next four-digit number.
2. State the problem, constraints, options, decision, consequences, and safety implications.
3. Open the ADR before or with implementation; do not use implementation as the only record of a boundary change.
4. Record meaningful objections and alternatives. An accepted ADR is immutable except for corrections and links.
5. Supersede a decision with a new ADR and update this index. Do not rewrite history to make an earlier decision appear different.

Statuses are `Proposed`, `Accepted`, `Rejected`, `Deprecated`, or `Superseded by ADR-NNNN`. Governance and approval requirements are defined in [GOVERNANCE.md](../../GOVERNANCE.md).
