#!/usr/bin/env python3
"""Dry-run stand-in for a model server (vLLM and the like) that speaks the OpenAI API.

    fake-openai.py [serve <model>] [--host 127.0.0.1] [--port <n>] [--served-model-name <name>] [other flags, ignored]

It takes a vLLM command line, so the launch's own start script can run it: symlink it as the `vllm` that
script calls. Without --port it takes a free one from 20000 up (below the range a system hands out for
outgoing connections) and prints `PORT <n>`. Answers /health, /v1/models, /v1/chat/completions (also
streamed), /v1/completions, /tokenize and /metrics (the requests it is answering now). A scenario sets, in
the environment:

    DRY_READY_AFTER=<seconds>|never   the port is taken at the start and answers that long after it (default
                                      0), as with vLLM; never: nothing ever answers, as when loading hangs
    DRY_FAIL_AT=3 | 3,5 | 3-          these requests get a 500; `3-` is the third and every one after it.
                                      Counted from 1 per --port, on over restarts of the server within one
                                      dry run; without --port in each server process
    DRY_REPLY=<file>                  the text of every answer (default: ok); a .py file answers by request
    DRY_ENGINE=1                      a child process named VLLM::EngineCore, as vLLM has: gone with the
                                      server on TERM, left behind by a KILL; the server ends when it dies.
                                      Other launches on this host that count engines count it too

A DRY_REPLY=<file>.py defines reply(n, path, body), n as DRY_FAIL_AT counts and body the request, and
returns the text or a dict of any of content, reasoning, tool_calls ([(name, arguments), ...]),
finish_reason, usage and status (429: that error instead of an answer). It may sleep, read a record, keep
the body. It may also define tokens(body), the prompt's length for /tokenize and usage (default 1).
"""
import argparse
import json
import os
import runpy
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from gpu_wait import DIR, trace

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
ap.add_argument("model", nargs="*", help="serve <model>")
ap.add_argument("--host", default="127.0.0.1")
ap.add_argument("--port", type=int)
ap.add_argument("--served-model-name", nargs="+")
ap.add_argument("--max-model-len", type=int)
a, _ = ap.parse_known_args()
MODEL = (a.model or ["fake"])[-1]
NAMES = a.served_model_name or [os.path.basename(MODEL)]
FAIL_AT = [n.partition("-") for n in os.environ.get("DRY_FAIL_AT", "").split(",") if n]
READY_AFTER = os.environ.get("DRY_READY_AFTER", "0")
REPLY, TEXT = os.environ.get("DRY_REPLY", ""), "ok"


def reply(n, path, body):
    return TEXT


def tokens(body):
    return 1


if REPLY.endswith(".py"):
    script = runpy.run_path(REPLY)
    reply, tokens = script["reply"], script.get("tokens", tokens)
elif REPLY:
    with open(REPLY, encoding="utf-8") as f:
        TEXT = f.read()
COUNT = os.path.join(DIR, f"requests.{a.port}") if a.port else os.devnull   # one byte per request so far
requests, running, lock = os.path.getsize(COUNT) if os.path.exists(COUNT) else 0, 0, threading.Lock()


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
            card = {"object": "model", "root": MODEL, "max_model_len": a.max_model_len}
            self.answer(200, json.dumps({"object": "list", "data": [{"id": n, **card} for n in NAMES]}).encode())
        elif self.path == "/metrics":
            self.answer(200, f'vllm:num_requests_running{{engine="0"}} {running}\nvllm:num_requests_waiting{{engine="0"}} 0\n'.encode(), "text/plain")
        else:
            self.answer(200 if self.path == "/health" else 404, b"{}")

    def do_POST(self):
        global requests, running
        query = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/tokenize":
            return self.answer(200, json.dumps({"count": tokens(query), "max_model_len": a.max_model_len, "tokens": []}).encode())
        if self.path not in ("/v1/chat/completions", "/v1/completions"):
            return self.answer(404, b"{}")
        with lock:
            requests += 1
            running += 1
            n = requests
            with open(COUNT, "a") as f:
                f.write(".")
        try:
            self.complete(n, query)
        finally:
            with lock:
                running -= 1

    def complete(self, n, query):
        failed = any(n == int(first) or (onward and n > int(first)) for first, onward, _ in FAIL_AT)
        said = {"status": 500} if failed else reply(n, self.path, query)
        said = {"content": said} if isinstance(said, str) else said
        status = said.get("status", 200)
        trace("request", n, self.path, status)
        if status != 200:
            return self.answer(status, json.dumps({"error": {"message": f"dry run: request {n} gets a {status}"}}).encode())
        stream, chat = bool(query.get("stream")), self.path == "/v1/chat/completions"
        message = {"role": "assistant", "content": said.get("content")}
        if said.get("reasoning"):   # vLLM renamed the field: clients read one or the other
            message["reasoning"] = message["reasoning_content"] = said["reasoning"]
        if said.get("tool_calls"):
            message["tool_calls"] = [{"index": i, "id": f"call-{n}-{i}", "type": "function",
                                      "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}
                                     for i, (name, args) in enumerate(said["tool_calls"])]
        usage = {"prompt_tokens": tokens(query), "completion_tokens": 1, **said.get("usage", {})}
        usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        head = {"id": f"dry-{n}", "object": "chat.completion" + ".chunk" * stream if chat else "text_completion", "created": int(time.time()),
                "model": query.get("model")}
        body = {**head, "choices": [{"index": 0, "finish_reason": said.get("finish_reason", "tool_calls" if said.get("tool_calls") else "stop"),
                                     **({"delta" if stream else "message": message} if chat else {"text": said.get("content")})}], "usage": usage}
        if not stream:
            return self.answer(200, json.dumps(body).encode())
        chunks = [body]
        if (query.get("stream_options") or {}).get("include_usage"):   # then it comes in a last chunk of its own
            chunks = [{**body, "usage": None}, {**head, "choices": [], "usage": usage}]
        self.answer(200, "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode() + b"data: [DONE]\n\n", "text/event-stream")

    def log_message(self, *_):
        pass


class Server(ThreadingHTTPServer):
    request_queue_size = 256   # Python's own is 5: many clients connecting at once would be refused


def start_engine():
    name = os.path.join(DIR, "VLLM::EngineCore")   # ps and pgrep see it, cut to 15 characters, and argv[0] in full
    if not os.path.islink(name):
        os.symlink(sys.executable, name)   # not sleep: the Rust coreutils refuse to run under another name
    engine = subprocess.Popen(["VLLM::EngineCore", "-Sc", "import time; time.sleep(1e9)"], executable=name,
                              env={**os.environ, "PYTHONHOME": f"{sys.base_prefix}:{sys.base_exec_prefix}"})

    def stop(*_):
        engine.kill()
        os._exit(0)

    def follow():
        engine.wait()
        print("EngineDeadError", flush=True)
        os._exit(1)

    signal.signal(signal.SIGTERM, stop)
    threading.Thread(target=follow, daemon=True).start()


port = a.port or free_port()
server = Server((a.host, port), Handler, bind_and_activate=False)
server.server_bind()
if os.environ.get("DRY_ENGINE"):
    start_engine()
if READY_AFTER == "never":
    trace("server never ready")
    threading.Event().wait()
time.sleep(float(READY_AFTER))
server.server_activate()
trace("server ready on port", port)
print(f"PORT {port}\nApplication startup complete.", flush=True)
server.serve_forever()
