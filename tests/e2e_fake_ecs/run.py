#!/usr/bin/env python3
"""Local end-to-end course: Plan -> approval -> Grant -> Runner -> emulated ECS.

Real Control Plane, Runner, PostgreSQL and Temporal; STS/ECS are fake_aws.py and
Datadog is fake_datadog.py, run beside the Runner in a container (Docker Desktop).
Development keys are generated per run. No real AWS account is contacted.
Usage: python3 tests/e2e_fake_ecs/run.py --out DIR
"""
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import fake_aws

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
COMPOSE = ["docker", "compose", "-p", "themisy-e2e", "-f", os.path.join(ROOT, "deploy/compose/compose.yaml")]
CONTROL, FAKE = "http://localhost:8080", "http://127.0.0.1:4577"
TENANT, GROUP, RUNNER = "tenant-e2e", "staging-ap-northeast-1", "runner-e2e-1"
IMAGE = "public.ecr.aws/lambda/python:3.14"  # only used to run Python and the Linux Runner
HOST = "host.docker.internal"
CONTAINER = "themisy-e2e-runner"
IDP, MANIFESTS = "https://idp.example.invalid", "https://approvals.example.invalid"
USER, AGENT, DELEGATION = "user-e2e", "agent-e2e", "delegation-e2e"
DB = "postgres://themisy:themisy@localhost:5432/{}?sslmode=disable"


def b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def stamp(delta=timedelta()):
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def write(path, content, mode=0o600):
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as handle:
        handle.write(content if isinstance(content, str) else json.dumps(content, indent=2))
    return path


class Key:
    """Throwaway Ed25519 key handled through openssl."""

    def __init__(self, directory, name):
        seed = os.urandom(32)
        der = bytes.fromhex("302e020100300506032b657004220420") + seed
        pem = "-----BEGIN PRIVATE KEY-----\n" + base64.encodebytes(der).decode() + "-----END PRIVATE KEY-----\n"
        self.pem = write(os.path.join(directory, name + ".pem"), pem)
        self.seed = write(os.path.join(directory, name + ".seed"), b64(seed))
        out = subprocess.run(["openssl", "pkey", "-in", self.pem, "-pubout", "-outform", "DER"],
                             capture_output=True, check=True).stdout
        self.public = b64(out[-32:])
        self.public_file = write(os.path.join(directory, name + ".pub"), self.public)

    def jwt(self, claims):
        head = b64(json.dumps({"alg": "EdDSA", "kid": "e2e-oidc", "typ": "JWT"}).encode())
        message = head + "." + b64(json.dumps(claims).encode())
        path = write(self.pem + ".msg", message)
        signature = subprocess.run(["openssl", "pkeyutl", "-sign", "-rawin", "-inkey", self.pem, "-in", path],
                                   capture_output=True, check=True).stdout
        return message + "." + b64(signature)


def trust(version, key_id, key, **extra):
    window = {"issued_at": stamp(timedelta(minutes=-5)), "expires_at": stamp(timedelta(hours=12))}
    entry = {"key_id": key_id, "public_key": key.public, "status": "active",
             "not_before": window["issued_at"], "not_after": window["expires_at"]}
    return dict(version=version, keys=[entry], **window, **extra)


CONTRACT = """apiVersion: execution.themisy.io/v1alpha1
kind: ServiceContract
metadata:
  name: demo-api
  owner: demo-team
  repository: github.com/example/demo-api
  riskTier: high
environments:
  staging:
    releaseProfile: ecs-rolling-standard
    runnerGroup: staging-ap-northeast-1
    capabilities: [deploy, get_status, verify_runtime, rollback]
    rollbackTargetHash: ROLLBACK_TARGET_HASH
dependencies: []
verification:
  profile: demo-runtime
  observationWindow: 1m
  checks:
    - type: error-rate
      threshold: < 1%
rollback:
  capability: automatic
  strategy: previous-task-definition
  deadline: 10m
"""


class Course:
    def __init__(self, out, metric):
        self.out = out
        self.metric = metric
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="themisy-e2e-"))
        self.processes = []
        self.keys = {name: Key(self.work, name) for name in ("grant", "result", "oidc", "manifest")}

    def path(self, name):
        return os.path.join(self.work, name)

    def spawn(self, name, command, env=None):
        log = open(os.path.join(self.out, name + ".log"), "a")
        process = subprocess.Popen(command, cwd=ROOT, env=env or os.environ.copy(), stdout=log, stderr=log)
        self.processes.append(process)
        return process

    def run(self, command, env=None, check=True):
        done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
        if check and done.returncode:
            raise RuntimeError(f"{command[0]} failed: {done.stderr[-2000:]} {done.stdout[-2000:]}")
        return done

    def wait(self, what, probe, seconds=90):
        end, last = time.time() + seconds, None
        while time.time() < end:
            try:
                value = probe()
                if value:
                    return value
            except Exception as error:  # startup polling
                last = error
            time.sleep(1)
        raise RuntimeError(f"timed out waiting for {what}: {last}")

    def api(self, method, path, body=None, actor=USER):
        request = urllib.request.Request(CONTROL + path, method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"X-Actor-ID": actor, "X-Tenant-ID": TENANT,
                                                  "X-Actor-Roles": "service-owner",
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{method} {path}: {error.code} {error.read().decode()[:600]}")

    def provision(self):
        os.makedirs(self.path("contracts"))
        # Pin the reviewed predecessor; without this no compensation is authorized.
        predecessor = write(self.path("predecessor.yaml"), f"""service: demo-api
environment: staging
region: {fake_aws.REGION}
cluster_arn: {fake_aws.CLUSTER}
service_arn: {fake_aws.SERVICE}
rollback_task_definition: {fake_aws.PREFIX}:task-definition/demo-api:1
rollback_container_digests: {{app: "sha256:{'c' * 64}"}}
""")
        pinned = self.run(["go", "run", "./cmd/rollbacktarget", "-config", predecessor]).stdout.strip()
        write(self.path("contracts/demo-api.yaml"), CONTRACT.replace("ROLLBACK_TARGET_HASH", pinned))
        # Same profiles with a 1 minute observation window to keep the course short.
        os.makedirs(self.path("profiles"))
        for name in os.listdir(os.path.join(ROOT, "examples/profiles")):
            with open(os.path.join(ROOT, "examples/profiles", name)) as handle:
                write(self.path("profiles/" + name), handle.read().replace("observationWindow: 5m", "observationWindow: 1m"))
        self.certificates()
        write(self.path("token"), b64(os.urandom(32)))
        write(self.path("grant-trust.json"), trust("themisy.grant-trust/v1", "e2e-grant", self.keys["grant"],
                                                    issuer=CONTROL, tenant_id=TENANT))
        write(self.path("result-trust.json"), trust("themisy.result-trust/v1", "e2e-result", self.keys["result"],
                                                     runner_id=RUNNER, tenant_id=TENANT, runner_group=GROUP))
        write(self.path("delegations.json"), [{
            "ID": DELEGATION, "Issuer": IDP, "UserSubject": USER, "AgentID": AGENT,
            "Actions": ["release.deploy", "release.rollback", "release.verify"],
            "ServiceSelectors": ["demo-api"], "Environments": ["staging"],
            "MaximumRisk": "high", "ExpiresAt": stamp(timedelta(hours=6))}])
        write(self.path("themisy.yaml"), f"""context: {{mode: synthetic}}
policy: {{mode: embedded}}
identity: {{mode: development-headers}}
mode: all
http: {{address: "127.0.0.1:8080"}}
database: {{url: "{DB.format('themisy')}", auto_migrate: true}}
temporal: {{address: "localhost:7233", namespace: default, task_queue: themisy-e2e}}
planning: {{contracts: "{self.path('contracts')}", profiles: "{self.path('profiles')}"}}
grants:
  issuer: {CONTROL}
  ttl: 5m
  signing: {{provider: development, key_id: e2e-grant, private_key_file: "{self.keys['grant'].seed}"}}
runner_transport:
  registrations:
    - {{result_trust_bundle_file: "{self.path('result-trust.json')}", runner_id: {RUNNER}, tenant_id: {TENANT}, runner_group: {GROUP}, token_file: "{self.path('token')}"}}
""")
        arn = f"{fake_aws.PREFIX}:task-definition/demo-api:"
        role = f"arn:aws:iam::{fake_aws.ACCOUNT}:role/fake-"
        definitions = "".join(f"""
        - artifact_digest: {digest}
          task_definition_arn: {arn}{revision}
          expected_container_digests: {{app: "{digest}"}}
          expected_task_definitions: ["{arn}1", "{arn}2"]""" for revision, digest in
                              ((2, fake_aws.DIGEST), (3, fake_aws.BAD_DIGEST)))
        write(self.path("runner.yaml"), f"""mode: development
context: {{mode: synthetic}}
result_signing: {{provider: development, key_id: e2e-result, private_key_file: "{self.keys['result'].seed}"}}
runner_id: {RUNNER}
runner_group: {GROUP}
tenant_id: {TENANT}
health_address: "127.0.0.1:8091"
control_plane: {{address: "http://{HOST}:8080", issuer: "{CONTROL}", token_file: "{self.path('token')}", trust_bundle_file: "{self.path('grant-trust.json')}"}}
identity: {{issuer: "{IDP}", audience: themisy, trust_key_id: e2e-oidc, trust_key_file: "{self.keys['oidc'].public_file}", delegations_file: "{self.path('delegations.json')}"}}
journal: {{database_url: "{DB.format('runner_journal').replace('localhost', HOST)}"}}
manifests: {{file: "{self.path('manifest.json')}", issuer: "{MANIFESTS}", trust_key_id: e2e-manifest, trust_key_file: "{self.keys['manifest'].public_file}"}}
adapters:
  ecs:
    targets:
      - service: demo-api
        environment: staging
        region: {fake_aws.REGION}
        cluster_arn: {fake_aws.CLUSTER}
        service_arn: {fake_aws.SERVICE}
        verify_role_arn: {role}verify
        deploy_role_arn: {role}deploy
        rollback_role_arn: {role}rollback
        rollback_task_definition: {arn}1
        rollback_container_digests: {{app: "sha256:{'c' * 64}"}}
        task_definitions:{definitions}
  datadog:
    site: datadoghq.com
    queries:
      - {{service: demo-api, environment: staging, expression: "max:demo.error_rate{{env:staging}}", comparator: lte, threshold: 1.0, aggregation: max, minimum_points: 1, maximum_age: 2m}}
credentials: {{datadog_credential_file: "{self.path('datadog.json')}"}}
capabilities: [release.deploy, release.rollback, release.verify]
""")
        # Startup requires a credential. It is fake; api.datadoghq.com resolves to the fake.
        write(self.path("datadog.json"), {"api_key": "fake", "app_key": "fake", "expires_at": stamp(timedelta(hours=6))})

    def certificates(self):
        new = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1"]
        self.run(new + ["-keyout", self.path("ca.key"), "-out", self.path("ca.pem"), "-subj", "/CN=e2e-ca"])
        self.run(new + ["-keyout", self.path("dd.key"), "-out", self.path("dd.pem"), "-subj", "/CN=api.datadoghq.com",
                        "-CA", self.path("ca.pem"), "-CAkey", self.path("ca.key"),
                        "-addext", "subjectAltName=DNS:api.datadoghq.com", "-addext", "basicConstraints=CA:FALSE"])

    def start_stack(self):
        self.run(COMPOSE + ["up", "-d", "postgres", "temporal"])
        psql = COMPOSE + ["exec", "-T", "postgres", "psql", "-U", "themisy", "-d", "themisy", "-c"]
        self.wait("postgres", lambda: self.run(psql + ["select 1"]).returncode == 0)
        self.run(psql + ["create database runner_journal"], check=False)
        admin = COMPOSE + ["exec", "-T", "temporal", "temporal", "operator", "namespace", "describe",
                           "--namespace", "default", "--address", "temporal:7233"]
        self.wait("temporal", lambda: self.run(admin).returncode == 0, 180)
        for name in ("themisy", "planmanifest"):
            self.run(["go", "build", "-o", self.path(name), "./cmd/" + name])
        arch = self.run(["docker", "image", "inspect", "-f", "{{.Architecture}}", IMAGE]).stdout.strip()
        self.run(["go", "build", "-o", self.path("runner"), "./cmd/runner"],
                 env=dict(os.environ, GOOS="linux", GOARCH=arch, CGO_ENABLED="0"))
        self.spawn("fake-aws", [sys.executable, os.path.join(HERE, "fake_aws.py"),
                                "--log", os.path.join(self.out, "aws-calls.jsonl")])
        self.spawn("control-plane", [self.path("themisy"), "-config", self.path("themisy.yaml")])
        self.wait("control plane", lambda: urllib.request.urlopen(CONTROL + "/healthz", timeout=2))

    def release(self, name, digest):
        now = int(time.time())
        token = self.keys["oidc"].jwt({"iss": IDP, "sub": USER, "aud": "themisy", "iat": now - 5, "exp": now + 3600})
        intent = {"api_version": "execution.themisy.io/v1alpha1", "kind": "ReleaseIntent",
                  "request_id": name, "release_version": name, "tenant_id": TENANT,
                  "environment": "staging", "region": fake_aws.REGION, "cluster": "fake-stg",
                  "requested_by": USER, "subject_type": "user", "subject_issuer": IDP,
                  "user_identity_proof": token, "delegation_ref": DELEGATION,
                  "delegated_agent": {"id": AGENT, "scopes": ["release:deploy"]},
                  "changes": [{"service": "demo-api", "desired_version": digest,
                               "ci_success": True, "dependencies_healthy": True}]}
        return self.api("POST", "/v1/release-runs", intent)

    def get_run(self, run_id):
        return self.api("GET", "/v1/release-runs/" + run_id)

    def step_status(self, run_id, wanted):
        run = self.get_run(run_id)
        status = run["steps"][0]["status"]
        if status in wanted or run["status"] in ("FAILED", "SUCCEEDED", "CANCELLED"):
            return run
        return None

    def approve(self, run_id):
        def pending():
            found = [a["approval"] for a in self.api("GET", "/v1/approvals")["approvals"] or []
                     if a.get("run_id") == run_id and a["approval"]["status"] == "PENDING"]
            return found[0] if found else None
        approval = self.wait("approval request", pending)
        path = f"/v1/approvals/{approval['id']}:approve"
        try:
            self.api("POST", path, {"reason": "self approval probe"})
            raise AssertionError("requester was able to approve their own release")
        except RuntimeError as error:
            print("self-approval refused:", str(error)[-80:].strip())
        self.api("POST", path, {"reason": "e2e course"}, actor="approver-e2e")
        return approval["id"]

    def manifest(self, run_id, revision, extra=()):
        env = dict(os.environ, THEMISY_DATABASE_URL=DB.format("themisy"))
        done = self.run([self.path("planmanifest"), "-run", run_id, "-step", "demo-api", "-issuer", MANIFESTS,
                         "-revision", str(revision), "-development-key-file", self.keys["manifest"].seed,
                         "-development-key-id", "e2e-manifest", *extra], env=env)
        # Atomic replacement, as the manifest runbook requires: the Runner may be reading.
        os.replace(write(self.path("manifest.next"), done.stdout), self.path("manifest.json"))

    def container(self, entrypoint, arguments):
        # Only fake credentials: the host's AWS configuration is not mounted.
        env = {"AWS_ENDPOINT_URL": f"http://{HOST}:4577", "AWS_REGION": fake_aws.REGION,
               "AWS_ACCESS_KEY_ID": "FAKE-base", "AWS_SECRET_ACCESS_KEY": "fake",
               "AWS_EC2_METADATA_DISABLED": "true", "SSL_CERT_FILE": self.path("ca.pem")}
        command = ["docker", "run", "--rm", "--pull=never", "--name", CONTAINER,
                   "--add-host", "api.datadoghq.com:127.0.0.1",
                   "-v", f"{self.work}:{self.work}", "-v", f"{HERE}:/e2e:ro", "-v", f"{self.out}:/out"]
        for key, value in env.items():
            command += ["-e", f"{key}={value}"]
        return command + ["--entrypoint", entrypoint, IMAGE] + arguments

    def start_runner(self):
        runner = [self.path("runner"), "-config", self.path("runner.yaml")]
        self.run(self.container(runner[0], runner[1:] + ["-migrate-journal"]))
        self.runner = self.spawn("runner", self.container("python3", [
            "-B", "/e2e/fake_datadog.py", self.path("dd.pem"), self.path("dd.key"), str(self.metric),
            "/out/datadog-calls.jsonl", "--", *runner]))

    def deploy(self, name, digest, revision):
        run_id = self.release(name, digest)["id"]
        print(name, "run", run_id)
        print(name, "approval", self.approve(run_id))
        run = self.wait("step execution", lambda: self.step_status(run_id, ("EXECUTING",)))
        print(name, "step", run["steps"][0]["status"])
        self.manifest(run_id, revision)
        if not getattr(self, "runner", None):
            self.start_runner()
        seen = []
        rolled, frozen = [], []
        # The Control Plane dispatches the rollback Grant as soon as verification
        # fails, but its manifest can only be signed afterwards. With
        # --hold-rollback the operator freeze API holds delivery in between.
        queried = os.path.join(self.out, "datadog-calls.jsonl")

        def settled():
            run = self.get_run(run_id)
            state = (run["status"], run["steps"][0]["status"])
            if state not in seen:
                seen.append(state)
                print(name, stamp(), "run", state[0], "step", state[1], flush=True)
            if self.hold and os.path.exists(queried) and not frozen:
                self.api("POST", f"/v1/runners/{RUNNER}:freeze", {})
                print(name, "runner frozen", flush=True)
                frozen.append(True)
            if state[1] == "ROLLING_BACK" and not rolled:
                events = self.api("GET", f"/v1/release-runs/{run_id}/events")["events"]
                source = next(e["resource_id"] for e in events if e["action"] == "grant.issue"
                              and e.get("details", {}).get("capability") == "release.deploy")
                self.manifest(run_id, revision + 1, ("-capability", "release.rollback", "-source-grant", source,
                              "-external-execution-id", run["steps"][0]["execution"]["external_execution_id"]))
                print(name, "rollback manifest provisioned", flush=True)
                if frozen:
                    self.api("POST", f"/v1/runners/{RUNNER}:activate", {})
                    print(name, "runner activated", flush=True)
                rolled.append(True)
            return run["status"] in ("FAILED", "SUCCEEDED", "CANCELLED", "ROLLED_BACK", "PAUSED", "BLOCKED", "ESCALATED") or \
                state[1] in ("UNKNOWN", "FAILED", "BLOCKED", "ROLLED_BACK")
        try:
            self.wait("settled run", settled, 420)
        except RuntimeError as error:
            print(name, error)
        run = self.get_run(run_id)
        write(os.path.join(self.out, name + "-run.json"), run)
        write(os.path.join(self.out, name + "-events.json"), self.api("GET", f"/v1/release-runs/{run_id}/events"))
        print(name, "final run", run["status"], "step", run["steps"][0]["status"])
        return run

    def close(self):
        self.run(["docker", "stop", CONTAINER], check=False)
        for process in reversed(self.processes):
            process.terminate()
        for process in self.processes:
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
        shutil.rmtree(self.work, ignore_errors=True)  # throwaway keys of this run only


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True)
    parser.add_argument("--hold-rollback", action="store_true")
    parser.add_argument("--scenario", choices=("good", "unhealthy", "metric-fail"), default="good")
    args = parser.parse_args()
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    course = Course(out, "9.0,0.1" if args.scenario == "metric-fail" else "0.1")  # threshold is 1.0
    course.hold = args.hold_rollback and args.scenario == "metric-fail"
    try:
        course.provision()
        course.start_stack()
        digest = fake_aws.BAD_DIGEST if args.scenario == "unhealthy" else fake_aws.DIGEST
        course.deploy("e2e-" + args.scenario, digest, 1)
        with open(os.path.join(out, "aws-calls.jsonl")) as handle:
            calls = [json.loads(line) for line in handle]
        writes = [c for c in calls if c["operation"] == "UpdateService"]
        print("UpdateService calls:", len(writes), [c["caller"] for c in writes])
    finally:
        course.close()
        course.run(COMPOSE + ["down", "-v"], check=False)


if __name__ == "__main__":
    main()
