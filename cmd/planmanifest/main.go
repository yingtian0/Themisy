// planmanifest runs in the independent approval/provisioning environment, not
// in the Grant dispatcher. Its output is provisioned to the Runner as a file.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	awsconfig "github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/kms"
	"os"
	"os/signal"
	"syscall"
	"themisy/internal/application"
	"themisy/internal/grant"
	postgresstore "themisy/internal/store/postgres"
	"themisy/pkg/protocol"
	"time"
)

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
func run() error {
	runID := flag.String("run", "", "approved run ID")
	step := flag.String("step", "", "approved step ID")
	issuer := flag.String("issuer", "", "independent approval issuer")
	revision := flag.Int64("revision", 0, "monotonically increasing plan revision")
	capability := flag.String("capability", string(protocol.CapabilityDeploy), "typed operation")
	sourceGrant := flag.String("source-grant", "", "successful source Grant ID for rollback")
	external := flag.String("external-execution-id", "", "original execution for rollback")
	kmsID := flag.String("kms-key-id", "", "independent approval KMS Ed25519 key")
	devFile := flag.String("development-key-file", "", "protected development key; never use for production")
	devID := flag.String("development-key-id", "", "development key ID")
	watch := flag.Bool("watch", false, "keep signing dispatchable operations into -out")
	out := flag.String("out", "", "manifest file maintained by -watch")
	tenant := flag.String("tenant", "", "tenant served by -watch")
	group := flag.String("runner-group", "", "Runner group served by -watch")
	interval := flag.Duration("interval", time.Second, "-watch polling interval")
	flag.Parse()
	if *watch {
		if *revision == 0 {
			*revision = 1
		}
		if *runID != "" || *step != "" || *issuer == "" || *out == "" || *tenant == "" || *group == "" || *interval <= 0 || *revision < 1 || (*kmsID == "") == (*devFile == "") {
			return fmt.Errorf("watch requires issuer, tenant, runner-group, out and exactly one KMS or development signer; run and step are not accepted")
		}
	} else if *runID == "" || *step == "" || *issuer == "" || *revision < 1 || (*kmsID == "") == (*devFile == "") {
		return fmt.Errorf("run, step, issuer, revision and exactly one KMS or development signer are required")
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if !*watch {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, 30*time.Second)
		defer cancel()
	}
	var signer grant.Signer
	if *kmsID != "" {
		cfg, err := awsconfig.LoadDefaultConfig(ctx)
		if err != nil {
			return err
		}
		signer, err = grant.NewAWSKMSSigner(kms.NewFromConfig(cfg), *kmsID)
		if err != nil {
			return err
		}
	} else {
		var err error
		signer, _, err = grant.LoadDevelopmentSigner(*devFile, *devID)
		if err != nil {
			return err
		}
	}
	databaseURL := os.Getenv("THEMISY_DATABASE_URL")
	if databaseURL == "" {
		return fmt.Errorf("THEMISY_DATABASE_URL is required")
	}
	st, err := postgresstore.New(ctx, databaseURL)
	if err != nil {
		return err
	}
	defer st.Close()
	if *watch {
		return publish(ctx, &application.ManifestPublisher{Store: st, Signer: signer, Issuer: *issuer, TenantID: *tenant, RunnerGroup: *group, Path: *out, Revision: *revision}, *interval)
	}
	p, err := application.ApprovedManifest(ctx, st, signer, *issuer, application.GrantIssueRequest{RunID: *runID, StepID: *step, Capability: protocol.Capability(*capability), ExternalExecutionID: *external, SourceGrantID: *sourceGrant}, *revision, time.Now().UTC())
	if err != nil {
		return err
	}
	return json.NewEncoder(os.Stdout).Encode([]protocol.PlanManifest{p})
}

// publish repeats until interrupted. A failed pass is reported once and retried;
// nothing is signed that approved state does not allow.
func publish(ctx context.Context, publisher *application.ManifestPublisher, interval time.Duration) error {
	previous := ""
	for {
		added, err := publisher.Publish(ctx)
		for _, m := range added {
			fmt.Fprintf(os.Stderr, "published %s %s/%s expires %s\n", m.Action.Capability, m.RunID, m.StepID, m.ExpiresAt.Format(time.RFC3339))
		}
		message := ""
		if err != nil {
			message = err.Error()
		}
		if message != "" && message != previous {
			fmt.Fprintln(os.Stderr, message)
		}
		previous = message
		select {
		case <-ctx.Done():
			return nil
		case <-time.After(interval):
		}
	}
}
