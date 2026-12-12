package runner

import (
	"context"
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"os"
	"slices"
	"themisy/internal/grant"
	"themisy/internal/identity"
	"themisy/internal/store"
	"themisy/pkg/protocol"
	"time"
)

// ErrManifestNotProvisioned means no manifest for the operation exists yet. It
// is the only precondition a delivery may wait for; it never permits a Write.
var ErrManifestNotProvisioned = errors.New("plan manifest not provisioned")

type ManifestStore interface {
	PinManifest(context.Context, protocol.PlanManifest) error
	GetManifest(context.Context, string, string, string, string, protocol.Capability) (protocol.PlanManifest, error)
}

type ManifestContexts struct {
	Store                         ManifestStore
	Issuer, TenantID, RunnerGroup string
	Keys                          grant.KeyResolver
	Now                           func() time.Time
}

func (m *ManifestContexts) verify(ctx context.Context, p protocol.PlanManifest) error {
	if err := m.authentic(ctx, p); err != nil {
		return err
	}
	if now := m.now(); p.IssuedAt.After(now) || !p.ExpiresAt.After(now) {
		return errors.New("manifest expired or not yet valid")
	}
	return nil
}

func (m *ManifestContexts) now() time.Time {
	if m.Now != nil {
		return m.Now()
	}
	return time.Now().UTC()
}

// authentic checks trust boundary and signature, not the time window.
func (m *ManifestContexts) authentic(ctx context.Context, p protocol.PlanManifest) error {
	b, err := protocol.ManifestSigningMessage(p)
	if err != nil {
		return err
	}
	if p.Issuer != m.Issuer || p.TenantID != m.TenantID || p.RunnerGroup != m.RunnerGroup || m.Keys == nil {
		return errors.New("manifest trust boundary mismatch")
	}
	if p.Signature.Algorithm != grant.AlgorithmEd25519 {
		return errors.New("invalid manifest algorithm")
	}
	key, err := m.Keys.ResolveGrantKey(ctx, p.Issuer, p.Signature.KeyID)
	if err != nil {
		return err
	}
	signature, err := base64.RawURLEncoding.DecodeString(p.Signature.Value)
	if err != nil || len(key) != ed25519.PublicKeySize || !ed25519.Verify(key, b, signature) {
		return errors.New("invalid manifest signature")
	}
	return nil
}

func (m *ManifestContexts) Pin(ctx context.Context, p protocol.PlanManifest) error {
	if err := m.verify(ctx, p); err != nil {
		return err
	}
	if m.Store == nil {
		return errors.New("manifest store unavailable")
	}
	return m.Store.PinManifest(ctx, p)
}

// LoadFile is a separately signed, customer-provisioned distribution path. It
// accepts no Grant as an input and preserves the previous durable revision on
// failure. Callers must fail closed when this refresh fails.
func (m *ManifestContexts) LoadFile(ctx context.Context, path string) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	d := json.NewDecoder(io.LimitReader(f, 4<<20))
	d.DisallowUnknownFields()
	var manifests []protocol.PlanManifest
	if err = d.Decode(&manifests); err != nil {
		return err
	}
	if err = d.Decode(&struct{}{}); err != io.EOF {
		return errors.New("trailing manifest JSON")
	}
	// An expired entry grants nothing, so it is skipped instead of blocking the
	// other entries. Every entry must still be authentic.
	current := manifests[:0]
	for _, p := range manifests {
		if err = m.authentic(ctx, p); err != nil {
			return err
		}
		if !p.ExpiresAt.After(m.now()) {
			continue
		}
		if err = m.verify(ctx, p); err != nil {
			return err
		}
		current = append(current, p)
	}
	for _, p := range current {
		if err = m.Pin(ctx, p); err != nil {
			return err
		}
	}
	return nil
}

func (m *ManifestContexts) manifest(ctx context.Context, g protocol.ActionGrant) (protocol.PlanManifest, error) {
	if m.Store == nil {
		return protocol.PlanManifest{}, errors.New("manifest store unavailable")
	}
	p, err := m.Store.GetManifest(ctx, m.TenantID, m.RunnerGroup, g.RunID, g.StepID, g.Action.Capability)
	if err != nil {
		return p, err
	}
	if p.RunID != g.RunID || p.StepID != g.StepID || p.Action.Capability != g.Action.Capability {
		return p, errors.New("manifest execution binding mismatch")
	}
	return p, m.verify(ctx, p)
}

// Provisioned reports ErrManifestNotProvisioned when the operation has no
// current manifest. Content and signature are checked at execution.
func (m *ManifestContexts) Provisioned(ctx context.Context, g protocol.ActionGrant) error {
	if m.Store == nil {
		return errors.New("manifest store unavailable")
	}
	_, err := m.Store.GetManifest(ctx, m.TenantID, m.RunnerGroup, g.RunID, g.StepID, g.Action.Capability)
	if errors.Is(err, store.ErrNotFound) {
		return ErrManifestNotProvisioned
	}
	return err
}

// ResolveForGrant selects an independently pinned operation (deploy/rollback).
func (m *ManifestContexts) ResolveForGrant(ctx context.Context, g protocol.ActionGrant) (PinnedContext, error) {
	p, err := m.manifest(ctx, g)
	if err != nil {
		return PinnedContext{}, err
	}
	return PinnedContext{Compensation: p.Compensation, AuthorizationEpoch: p.AuthorizationEpoch, AuthorizationValidUntil: p.AuthorizationValidUntil, ContextIssuer: p.ContextIssuer, ContextRevision: p.ContextRevision, ContextExpiresAt: p.ContextExpiresAt, PolicyRevision: p.PolicyRevision, Revision: p.Revision, PlanHash: p.PlanHash, ContractHash: p.ContractHash, ProfileHash: p.ProfileHash, PolicyHash: p.PolicyHash, EvidenceHash: p.EvidenceHash, Target: p.Target, Action: p.Action, ApprovalRequired: p.ApprovalRequired}, nil
}
func (m *ManifestContexts) ResolveContext(context.Context, string, string) (PinnedContext, error) {
	return PinnedContext{}, errors.New("manifest requires typed grant selector")
}
func (m *ManifestContexts) VerifyApprovals(ctx context.Context, g protocol.ActionGrant, _ identity.Subject) error {
	p, err := m.manifest(ctx, g)
	if err != nil {
		return err
	}
	a := append([]string(nil), g.ApprovalProofs...)
	b := append([]string(nil), p.ApprovalProofs...)
	slices.Sort(a)
	slices.Sort(b)
	if !slices.Equal(a, b) {
		return errors.New("approval binding mismatch")
	}
	return nil
}
