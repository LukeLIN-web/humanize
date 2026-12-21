#!/usr/bin/env python3
"""Dry-run stand-in for a model server (vLLM and the like) that speaks the OpenAI API.

    fake-openai.py [serve <model>] [--host 127.0.0.1] [--port <n>] [--served-model-name <name>] [other flags, ignored]

It takes a vLLM command line, so the launch's own start script can run it: symlink it as the `vllm` that
script calls. Without --port it takes a free one from 20000 up (below the range a system hands out for
outgoing connections) and prints `PORT <n>`. Answers /health, /v1/models, /v1/chat/completions (also
streamed) and /v1/completions. A scenario sets, in the environment:

    DRY_READY_AFTER=<seconds>|never   the port opens that long after the start (default 0); never: the
                                      process lives and nothing answers, as when loading hangs
    DRY_FAIL_AT=3 | 3,5 | 3-          these requests, counted from 1 in each server process, get a 500;
                                      `3-` is the third and every one after it
    DRY_REPLY=<file>                  the text of every answer (default: ok)
"""
import argparse
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gpu_wait import trace

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
ap.add_argument("model", nargs="*", help="serve <model>")
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int)
ap.add_argument("--served-model-name", nargs="+")
a, _ = ap.parse_known_args()
NAMES = a.served_model_name or [os.path.basename((a.model or ["fake"])[-1])]
FAIL_AT = [n.partition("-") for n in os.environ.get("DRY_FAIL_AT", "").split(",") if n]
READY_AFTER = os.environ.get("DRY_READY_AFTER", "0")
REPLY = "ok"
if os.environ.get("DRY_REPLY"):
    with open(os.environ["DRY_REPLY"], encoding="utf-8") as f:
        REPLY = f.read()
requests, lock = 0, threading.Lock()


def free_port():
    for port in range(20000, 32768):
        with socket.socket() as s:
            try:
                s.bind((a.host, port))
                return port
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    def answer(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            self.answer(200, json.dumps({"object": "list", "data": [{"id": n, "object": "model"} for n in NAMES]}).encode())
        else:
            self.answer(200 if self.path == "/health" else 404, b"{}")

    def do_POST(self):
        global requests
        query = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        chat = self.path == "/v1/chat/completions"
        if not chat and self.path != "/v1/completions":
            return self.answer(404, b"{}")
        with lock:
            requests += 1
            n = requests
        failed = any(n == int(first) or (onward and n > int(first)) for first, onward, _ in FAIL_AT)
        trace("request", n, self.path, 500 if failed else 200)
        if failed:
            return self.answer(500, json.dumps({"error": {"message": f"dry run: DRY_FAIL_AT, request {n}"}}).encode())
        stream = bool(query.get("stream"))
        text = {"message" if not stream else "delta": {"role": "assistant", "content": REPLY}} if chat else {"text": REPLY}
        body = {"id": f"dry-{n}", "object": "chat.completion" + ".chunk" * stream if chat else "text_completion", "created": int(time.time()),
                "model": query.get("model"), "choices": [{"index": 0, "finish_reason": "stop", **text}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        if stream:
            self.answer(200, f"data: {json.dumps(body)}\n\ndata: [DONE]\n\n".encode(), "text/event-stream")
        else:
            self.answer(200, json.dumps(body).encode())

    def log_message(self, *_):
        pass


if READY_AFTER == "never":
    trace("server never ready")
    threading.Event().wait()
time.sleep(float(READY_AFTER))
port = a.port or free_port()
server = ThreadingHTTPServer((a.host, port), Handler)
trace("server ready on port", port)
print(f"PORT {port}\nApplication startup complete.", flush=True)
server.serve_forever()
