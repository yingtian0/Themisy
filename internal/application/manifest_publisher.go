package application

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"time"

	"themisy/internal/domain"
	"themisy/internal/grant"
	"themisy/internal/store"
	"themisy/pkg/protocol"
)

// ManifestPublisher keeps one Runner group's manifest file in step with
// approved durable state (ADR-0028). It runs on the approval side, never in the
// Grant dispatcher, and one instance owns a file.
//
// An entry is signed once and kept until it expires: the Runner pins it, so
// signing it again at the same revision would be refused. Losing the file while
// operations are open therefore requires a higher Revision.
type ManifestPublisher struct {
	Store                               store.DurableStore
	Signer                              grant.Signer
	Issuer, TenantID, RunnerGroup, Path string
	Revision                            int64
	Now                                 func() time.Time
}

// Publish adds a manifest for every dispatchable operation that has none and
// drops expired ones. A step that cannot be signed does not stop the others.
func (p *ManifestPublisher) Publish(ctx context.Context) ([]protocol.PlanManifest, error) {
	if p.Store == nil || p.Signer == nil || p.Issuer == "" || p.TenantID == "" || p.RunnerGroup == "" || p.Path == "" || p.Revision < 1 {
		return nil, errors.New("manifest publisher is not configured")
	}
	now := time.Now().UTC()
	if p.Now != nil {
		now = p.Now().UTC()
	}
	var existing []protocol.PlanManifest
	data, err := os.ReadFile(p.Path)
	missing := errors.Is(err, fs.ErrNotExist)
	if err != nil && !missing {
		return nil, err
	}
	if !missing {
		if err := json.Unmarshal(data, &existing); err != nil {
			return nil, fmt.Errorf("read published manifests: %w", err)
		}
	}
	entries := []protocol.PlanManifest{}
	published := map[string]bool{}
	for _, m := range existing {
		if m.ExpiresAt.After(now) {
			entries = append(entries, m)
			published[m.RunID+"\x00"+m.StepID+"\x00"+string(m.Action.Capability)] = true
		}
	}
	runs, err := p.Store.ListRuns()
	if err != nil {
		return nil, err
	}
	var added []protocol.PlanManifest
	var failures []error
	for _, run := range runs {
		if run.TenantID != p.TenantID || run.Status != domain.RunRunning {
			continue
		}
		for _, step := range run.Steps {
			request := GrantIssueRequest{RunID: run.ID, StepID: step.Service}
			switch step.Status {
			case domain.StepExecuting:
				request.Capability = protocol.CapabilityDeploy
			case domain.StepRollingBack:
				request.Capability = protocol.CapabilityRollback
			default:
				continue
			}
			if published[run.ID+"\x00"+step.Service+"\x00"+string(request.Capability)] || stepRunnerGroup(*run, step.Service) != p.RunnerGroup {
				continue
			}
			if request.Capability == protocol.CapabilityRollback {
				if err := p.rollbackSource(ctx, step, &request); err != nil {
					failures = append(failures, fmt.Errorf("%s/%s: %w", run.ID, step.Service, err))
					continue
				}
			}
			m, err := ApprovedManifest(ctx, p.Store, p.Signer, p.Issuer, request, p.Revision, now)
			if err != nil {
				failures = append(failures, fmt.Errorf("%s/%s: %w", run.ID, step.Service, err))
				continue
			}
			if m.ExpiresAt.After(now) {
				added = append(added, m)
			}
		}
	}
	entries = append(entries, added...)
	if missing || len(added) > 0 || len(entries) != len(existing) {
		if err := replaceFile(p.Path, entries); err != nil {
			return nil, err
		}
	}
	return added, errors.Join(failures...)
}

// rollbackSource finds the succeeded deploy Grant recorded for this step.
// ApprovedManifest verifies the full binding.
func (p *ManifestPublisher) rollbackSource(ctx context.Context, step domain.ReleaseStep, request *GrantIssueRequest) error {
	if step.Execution == nil {
		return errors.New("no source execution")
	}
	events, err := p.Store.AuditEvents(request.RunID)
	if err != nil {
		return err
	}
	for _, event := range slices.Backward(events) {
		if event.Action != "grant.issue" || fmt.Sprint(event.Details["capability"]) != string(protocol.CapabilityDeploy) || fmt.Sprint(event.Details["step_id"]) != step.Service {
			continue
		}
		record, err := p.Store.GetGrantDispatch(ctx, event.ResourceID)
		if err != nil {
			return err
		}
		if record.Status == store.GrantDispatchSucceeded && record.Grant.IdempotencyKey == step.Execution.IdempotencyKey {
			request.SourceGrantID = record.Grant.GrantID
			request.ExternalExecutionID = step.Execution.ExternalExecutionID
			return nil
		}
	}
	return errors.New("no succeeded source Grant")
}

func stepRunnerGroup(run domain.ReleaseRun, service string) string {
	for _, phase := range run.Plan.Phases {
		for _, planned := range phase.Steps {
			if planned.Service == service {
				return planned.Scheduling.RunnerGroup
			}
		}
	}
	return ""
}

// replaceFile swaps the file atomically so the Runner never reads a partial one.
func replaceFile(path string, manifests []protocol.PlanManifest) error {
	data, err := json.Marshal(manifests)
	if err != nil {
		return err
	}
	temp, err := os.CreateTemp(filepath.Dir(path), ".manifest-*")
	if err != nil {
		return err
	}
	defer os.Remove(temp.Name())
	_, err = temp.Write(data)
	if err == nil {
		err = temp.Chmod(0o644)
	}
	if err == nil {
		err = temp.Sync()
	}
	if closeErr := temp.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	return os.Rename(temp.Name(), path)
}
