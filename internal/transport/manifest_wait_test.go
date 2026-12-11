package transport

import (
	"context"
	"net/http/httptest"
	"testing"
	"time"

	"themisy/internal/application"
	"themisy/internal/grant"
	runnercore "themisy/internal/runner"
	"themisy/internal/store"
	"themisy/pkg/protocol"
)

func TestRunnerWaitsForManifestBeforeExecuting(t *testing.T) {
	for _, test := range []struct {
		name         string
		readyAfter   int // 0 never
		freezeAfter  int // 0 never
		ttl          time.Duration
		executions   int
		acks         int // minimum
		dispatch     store.GrantDispatchStatus
		resultReason string
	}{
		{name: "published after delivery", readyAfter: 4, ttl: time.Minute, executions: 1, acks: 2, dispatch: store.GrantDispatchSucceeded},
		{name: "never published", ttl: 400 * time.Millisecond, acks: 2, dispatch: store.GrantDispatchUnknown, resultReason: "MANIFEST_NOT_PROVISIONED"},
		{name: "frozen while waiting", freezeAfter: 2, ttl: time.Minute, acks: 1, dispatch: store.GrantDispatchStatus("ACKED")},
	} {
		t.Run(test.name, func(t *testing.T) {
			ctx := context.Background()
			memory := store.NewMemory()
			signer, _, _ := grant.NewDevelopmentSigner("fixture")
			issuer, _ := application.NewGrants(memory, signer, "https://control.example", test.ttl)
			run := approvedTransportRun(time.Now().UTC())
			memory.CreateRun(run)
			issued, _, err := issuer.Issue(ctx, application.GrantIssueRequest{RunID: run.ID, StepID: "payment-api", Capability: protocol.CapabilityDeploy})
			if err != nil {
				t.Fatal(err)
			}
			server := httptest.NewServer((&RunnerServer{ResultVerifier: testReportVerifier(), Store: memory, Audit: memory, Auth: StaticRunnerAuthenticator{"runner-1": {TenantID: "tenant-1", RunnerGroup: "prod-jp", Token: "secret"}}}).Handler())
			defer server.Close()
			runtime := runnercore.NewRuntimeState(1)
			checks, executions := 0, 0
			client := &RunnerClient{ResultSigner: testReportSigner(), TenantID: "tenant-1", RunnerGroup: "prod-jp", BaseURL: server.URL, RunnerID: "runner-1", Token: "secret", Wait: time.Millisecond, Runtime: runtime,
				ManifestInterval: 20 * time.Millisecond, LeaseRenewal: 20 * time.Millisecond,
				BeforeExecute: func(context.Context, protocol.ActionGrant) error {
					checks++
					if checks == test.freezeAfter {
						runtime.SetMode(protocol.RunnerModeFrozen)
					}
					if checks == test.readyAfter {
						return nil
					}
					return runnercore.ErrManifestNotProvisioned
				}}
			executor := recoveryExecutorFunc(func(_ context.Context, g protocol.ActionGrant) (protocol.Result, error) {
				executions++
				return protocol.Result{ProtocolVersion: protocol.VersionV1Alpha1, GrantID: g.GrantID, RunID: g.RunID, StepID: g.StepID, Status: protocol.ResultSucceeded, ExternalExecutionID: "deployment-1", CompletedAt: time.Now().UTC()}, nil
			})
			if delivered, err := client.RunOnce(ctx, executor); err != nil || !delivered {
				t.Fatalf("delivered=%v err=%v", delivered, err)
			}
			stored, err := memory.GetGrantDispatch(ctx, issued.Grant.GrantID)
			if err != nil || stored.Status != test.dispatch || stored.Result.ReasonCode != test.resultReason {
				t.Fatalf("status=%v reason=%q err=%v", stored.Status, stored.Result.ReasonCode, err)
			}
			events, _ := memory.AuditEvents(run.ID)
			acks := 0
			for _, event := range events {
				if event.Action == "grant.ack" {
					acks++
				}
			}
			if executions != test.executions || acks < test.acks {
				t.Fatalf("executions=%d acks=%d checks=%d", executions, acks, checks)
			}
		})
	}
}
