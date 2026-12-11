#!/usr/bin/env python3
"""Runs inside the Runner's container: a fake api.datadoghq.com, then the Runner.

NOT Datadog. It returns one fresh point and checks no keys. VALUES is comma separated: one
per query, the last one repeating (e.g. 9.0,0.1 = breach, then recovery).
Usage: fake_datadog.py CERT KEY VALUES LOG -- RUNNER_COMMAND...
"""
import json
import signal
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def main():
    cert, key, values, log = sys.argv[1:5]
    remaining = [float(item) for item in values.split(",")]
    command = sys.argv[sys.argv.index("--") + 1:]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            value = remaining.pop(0) if len(remaining) > 1 else remaining[0]
            until = min(int(query["to"][0]), int(time.time()))
            sample = max(int(query["from"][0]), until - 5)
            payload = json.dumps({"status": "ok", "series": [{"pointlist": [[sample * 1000, value]]}]}).encode()
            with open(log, "a") as handle:
                handle.write(json.dumps({"at": int(time.time()), "path": url.path, "query": query["query"][0],
                                         "from": query["from"][0], "to": query["to"][0], "value": value}) + "\n")
            time.sleep(4)  # gives the course time to freeze the Runner before it reports
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    runner = subprocess.Popen(command)
    signal.signal(signal.SIGTERM, lambda *args: runner.terminate())
    return runner.wait()


if __name__ == "__main__":
    sys.exit(main())
