package application

import (
	"strings"
	"testing"
	"time"

	"themisy/internal/domain"
	"themisy/internal/store"
	"themisy/pkg/protocol"
)

var observationFlowTargetHash = "sha256:" + strings.Repeat("b", 64)

func (s *observationFlowSource) CompensationTargetHash(protocol.Target) (string, error) {
	return observationFlowTargetHash, nil
}

// A rollback authorized by a v1alpha2 compensation binding must still be
// observable: the read-only verify Grant cannot inherit the write permission.
func TestSignedObservationFlowVerifiesCompensatedRollback(t *testing.T) {
	testObservationFlow(t, store.NewMemory(), store.NewMemory(), observationFlowOptions{Prepare: func(run *domain.ReleaseRun) {
		now := time.Now().UTC()
		run.Plan.CreatedAt = now.Add(-time.Minute)
		run.Plan.ExpiresAt = now.Add(15 * time.Minute)
		run.Plan.Phases[0].Steps[1].RollbackDeadline = "2m"
		run.Plan.Phases[0].Steps[1].RollbackTargetHash = observationFlowTargetHash
		run.Steps[1].Approval.ExpiresAt = run.Plan.ExpiresAt
	}})
}
