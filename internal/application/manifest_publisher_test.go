package application

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"themisy/internal/domain"
	"themisy/internal/grant"
	runnercore "themisy/internal/runner"
	"themisy/internal/store"
	"themisy/pkg/protocol"
)

func TestManifestPublisherFollowsApprovedState(t *testing.T) {
	ctx := context.Background()
	now := time.Now().UTC()
	st := store.NewMemory()
	run := grantRun(now)
	run.Plan.CreatedAt = now.Add(-time.Minute)
	run.Plan.ExpiresAt = now.Add(15 * time.Minute)
	run.Plan.Phases[0].Steps[1].RollbackDeadline = "2m"
	run.Plan.Phases[0].Steps[1].RollbackTargetHash = "sha256:" + strings.Repeat("b", 64)
	run.Steps[1].Approval.ExpiresAt = run.Plan.ExpiresAt
	if _, _, err := st.CreateRun(run); err != nil {
		t.Fatal(err)
	}
	approvalSigner, approvalKey, _ := grant.NewDevelopmentSigner("approval-key")
	path := filepath.Join(t.TempDir(), "manifest.json")
	publisher := &ManifestPublisher{Store: st, Signer: approvalSigner, Issuer: "approval", TenantID: run.TenantID, RunnerGroup: "payments-prod", Path: path, Revision: 1, Now: func() time.Time { return now }}
	runner := &runnercore.ManifestContexts{Store: store.NewMemory(), Issuer: "approval", TenantID: run.TenantID, RunnerGroup: "payments-prod", Keys: grant.StaticKeys{"approval\x00approval-key": approvalKey}, Now: func() time.Time { return now }}
	publish := func(want int) []protocol.PlanManifest {
		t.Helper()
		added, err := publisher.Publish(ctx)
		if err != nil || len(added) != want {
			t.Fatalf("added=%d err=%v want %d", len(added), err, want)
		}
		// The Runner must accept every published state of the file.
		if err := runner.LoadFile(ctx, path); err != nil {
			t.Fatal(err)
		}
		data, err := os.ReadFile(path)
		if err != nil {
			t.Fatal(err)
		}
		var entries []protocol.PlanManifest
		if err := json.Unmarshal(data, &entries); err != nil {
			t.Fatal(err)
		}
		return entries
	}

	other := *publisher
	other.RunnerGroup, other.Path = "another-group", filepath.Join(t.TempDir(), "other.json")
	if added, err := other.Publish(ctx); err != nil || len(added) != 0 {
		t.Fatalf("signed for another Runner group: %d %v", len(added), err)
	}

	if entries := publish(1); entries[0].Action.Capability != protocol.CapabilityDeploy {
		t.Fatal("deploy manifest missing")
	}
	publish(0) // signed once

	issuerSigner, _, _ := grant.NewDevelopmentSigner("grant-key")
	issuer, err := NewGrants(st, issuerSigner, "control", time.Minute)
	if err != nil {
		t.Fatal(err)
	}
	issuer.Now = func() time.Time { return now }
	forward, _, err := issuer.Issue(ctx, GrantIssueRequest{RunID: run.ID, StepID: "payment-api", Capability: protocol.CapabilityDeploy})
	if err != nil {
		t.Fatal(err)
	}
	claimed, err := st.ClaimGrantDispatch(ctx, run.TenantID, "payments-prod", "runner", "delivery", now, now.Add(time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := st.CompleteGrantDispatch(ctx, forward.Grant.GrantID, "runner", claimed.DeliveryToken, protocol.Result{ProtocolVersion: protocol.VersionV1Alpha1, GrantID: forward.Grant.GrantID, RunID: run.ID, StepID: "payment-api", Status: protocol.ResultSucceeded, ExternalExecutionID: "ecs:source", CompletedAt: now}, now, domain.AuditEvent{ID: "complete", CorrelationID: run.ID, Action: "test.source", Timestamp: now}); err != nil {
		t.Fatal(err)
	}
	current, err := st.GetRun(run.ID)
	if err != nil {
		t.Fatal(err)
	}
	current.Steps[1].Status = domain.StepRollingBack
	current.Steps[1].Execution = &domain.Execution{ID: "execution", Status: string(store.ExecutionSucceeded), ExternalExecutionID: "ecs:source", IdempotencyKey: forward.Grant.IdempotencyKey, StartedAt: now, FinishedAt: now}
	if err := st.UpdateRun(current, current.StateVersion); err != nil {
		t.Fatal(err)
	}
	entries := publish(1)
	if len(entries) != 2 || entries[1].Action.Capability != protocol.CapabilityRollback || entries[1].Compensation == nil || entries[1].Compensation.SourceGrantID != forward.Grant.GrantID {
		t.Fatalf("rollback manifest missing: %+v", entries)
	}
	// The rollback entry must not hide the deploy entry of the same revision.
	for _, capability := range []protocol.Capability{protocol.CapabilityDeploy, protocol.CapabilityRollback} {
		if err := runner.Provisioned(ctx, protocol.ActionGrant{RunID: run.ID, StepID: "payment-api", Action: protocol.Action{Capability: capability}}); err != nil {
			t.Fatalf("%s: %v", capability, err)
		}
	}

	now = run.Plan.ExpiresAt
	// Expired entries are dropped and expired authority is never signed again.
	if added, err := publisher.Publish(ctx); err == nil || len(added) != 0 {
		t.Fatalf("expired authority signed: %d %v", len(added), err)
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != "[]" {
		t.Fatalf("expired entries kept: %s %v", data, err)
	}
}
