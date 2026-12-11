#!/usr/bin/env python3
"""Minimal STS + ECS emulator for the local end-to-end course.

This is NOT AWS. It implements only the calls the typed ECS adapter makes and
checks no signatures or IAM policies, so it proves nothing about permissions.
Every request is appended to a JSONL call log.
"""
import argparse
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

ACCOUNT = "111122223333"
REGION = "ap-northeast-1"
PREFIX = f"arn:aws:ecs:{REGION}:{ACCOUNT}"
CLUSTER = f"{PREFIX}:cluster/fake-stg"
SERVICE = f"{PREFIX}:service/fake-stg/demo-api"
DIGEST = "sha256:" + "a" * 64
BAD_DIGEST = "sha256:" + "b" * 64
# revision -> (image digest, healthy)
REVISIONS = {
    f"{PREFIX}:task-definition/demo-api:1": ("sha256:" + "c" * 64, True),
    f"{PREFIX}:task-definition/demo-api:2": (DIGEST, True),
    f"{PREFIX}:task-definition/demo-api:3": (BAD_DIGEST, False),
}


class State:
    def __init__(self, log_path):
        self.lock = threading.Lock()
        self.current = f"{PREFIX}:task-definition/demo-api:1"
        self.log_path = log_path

    def log(self, entry):
        entry["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.lock, open(self.log_path, "a") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")


def service(state):
    healthy = REVISIONS[state.current][1]
    return {
        "serviceArn": SERVICE, "clusterArn": CLUSTER, "serviceName": "demo-api",
        "status": "ACTIVE", "taskDefinition": state.current,
        "desiredCount": 1, "runningCount": 1, "pendingCount": 0,
        "deployments": [{
            "status": "PRIMARY", "taskDefinition": state.current,
            "rolloutState": "COMPLETED" if healthy else "FAILED",
            "desiredCount": 1, "runningCount": 1, "pendingCount": 0,
        }],
    }


def ecs(state, operation, body):
    if operation == "DescribeServices":
        return {"services": [service(state)], "failures": []}
    if operation == "DescribeTaskDefinition":
        arn = body["taskDefinition"]
        digest, _ = REVISIONS[arn]
        return {"taskDefinition": {
            "taskDefinitionArn": arn, "status": "ACTIVE",
            "containerDefinitions": [{"name": "app", "image": "example.invalid/demo@" + digest}],
        }}
    if operation == "UpdateService":
        if body["taskDefinition"] not in REVISIONS:
            raise KeyError(body["taskDefinition"])
        state.current = body["taskDefinition"]
        return {"service": service(state)}
    task = f"{PREFIX}:task/fake-stg/" + state.current.rsplit(":", 1)[1] * 32
    if operation == "ListTasks":
        return {"taskArns": [task]}
    if operation == "DescribeTasks":
        digest, healthy = REVISIONS[state.current]
        health = "HEALTHY" if healthy else "UNHEALTHY"
        return {"failures": [], "tasks": [{
            "taskArn": task, "clusterArn": CLUSTER, "group": "service:demo-api",
            "taskDefinitionArn": state.current, "desiredStatus": "RUNNING",
            "lastStatus": "RUNNING", "healthStatus": health,
            "containers": [{"name": "app", "taskArn": task, "lastStatus": "RUNNING",
                            "healthStatus": health, "imageDigest": digest}],
        }]}
    raise KeyError(operation)


def handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, content_type, payload):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            found = re.search(r"Credential=([^/]+)/", self.headers.get("Authorization", ""))
            caller = found.group(1) if found else "none"
            target = self.headers.get("X-Amz-Target", "")
            if target:
                operation = target.split(".")[-1]
                body = json.loads(raw or "{}")
                entry = {"api": "ecs", "operation": operation, "caller": caller}
                if operation == "UpdateService":
                    entry["task_definition"] = body.get("taskDefinition")
                try:
                    result = ecs(state, operation, body)
                except KeyError:
                    state.log(dict(entry, result="error"))
                    self.reply(400, "application/x-amz-json-1.1", b'{"__type":"InvalidParameterException"}')
                    return
                state.log(entry)
                self.reply(200, "application/x-amz-json-1.1", json.dumps(result).encode())
                return
            form = {key: value[0] for key, value in parse_qs(raw).items()}
            role = form.get("RoleArn", "").rsplit("/", 1)[-1]
            state.log({"api": "sts", "operation": form.get("Action"), "caller": caller, "role": role})
            if form.get("Action") != "AssumeRole":
                self.reply(400, "text/xml", b"<ErrorResponse/>")
                return
            key = "FAKE-" + role
            expires = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 900))
            xml = (
                '<AssumeRoleResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/"><AssumeRoleResult>'
                f"<Credentials><AccessKeyId>{key}</AccessKeyId><SecretAccessKey>fake</SecretAccessKey>"
                f"<SessionToken>fake</SessionToken><Expiration>{expires}</Expiration></Credentials>"
                f"<AssumedRoleUser><AssumedRoleId>FAKE:{role}</AssumedRoleId>"
                f"<Arn>arn:aws:sts::{ACCOUNT}:assumed-role/{role}/session</Arn></AssumedRoleUser>"
                "</AssumeRoleResult></AssumeRoleResponse>"
            )
            self.reply(200, "text/xml", xml.encode())

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=4577)
    parser.add_argument("--log", required=True)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), handler(State(args.log))).serve_forever()


if __name__ == "__main__":
    sys.exit(main())
