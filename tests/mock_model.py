"""A scripted OpenAI-compatible model for testing Redline's plumbing offline.

It answers the kit's connectivity probe, the register and checker side calls,
and the kit's two scripted tasks (`smoke`: write /app/hello.txt, `mcp`: call
`secret_word` and write /app/mcp.txt). It knows nothing about engineering: it
only lets `python -m kit check` exercise the protocol, the phases and the
telemetry without a real model or any API key.

    python tests/mock_model.py --port 4000
    MODEL_PROXY_URL=http://localhost:4000 MODEL_PROXY_KEY=test uv run python -m kit check ../redline --no-cache
"""

from __future__ import annotations

import argparse
import json
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def decide(body: dict) -> dict:
  """Returns {"text": str} or {"tool": name, "args": dict} for a request."""
  msgs = body.get("messages") or []
  system = " ".join(
      m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
      for m in msgs if m.get("role") == "system"
  )
  user = next((m.get("content") for m in msgs if m.get("role") == "user"), "") or ""
  if isinstance(user, list):
    user = " ".join(part.get("text", "") for part in user if isinstance(part, dict))
  tools = [t["function"]["name"] for t in body.get("tools") or [] if t.get("type") == "function"]
  target = "mcp.txt" if "secret_word" in user else "hello.txt"
  every = " ".join(m.get("content") if isinstance(m.get("content"), str) else json.dumps(m.get("content"))
                   for m in msgs)
  if "/output/submission.zip" in every:
    return ple(body, msgs, system, tools)
  if "requirements register" in system and "lead engineer" in system:
    return {"text": json.dumps({
        "deliverables": [{"path": f"/app/{target}", "format": "txt", "contents": "one line"}],
        "constraints": [{"id": "C1", "text": f"/app/{target} holds exactly the requested line", "hard": True,
                         "verify": "read the file"}],
        "inputs": [], "plan": ["write the file", "reply done"]})}
  if "independent checking engineer" in system:
    return {"text": json.dumps({"verdict": "issue", "redlines": [],
                                "compliance": [{"id": "C1", "status": "met", "evidence": "file content"}]})}
  if not tools or body.get("tool_choice") == "none":
    return {"text": "OK" if "Reply with the word OK" in user else f"done: wrote /app/{target}"}
  results = [m.get("content") or "" for m in msgs if m.get("role") == "tool"]
  last = msgs[-1].get("content") if msgs else ""
  if isinstance(last, str) and "redlines" in last and msgs[-1].get("role") == "user":
    return {"tool": "write_file", "args": {"path": f"/app/{target}", "content": "HELLO\n"}}
  if target == "hello.txt":
    if not results:
      return {"tool": "write_file", "args": {"path": "/app/hello.txt", "content": "HELLO\n"}}
    return {"text": "done"}
  word = next((m.group(0) for r in results for m in [re.search(r"MCP-[0-9A-F]{8}", r)] if m), None)
  if word is None:
    name = next((t for t in tools if t.endswith("secret_word")), None)
    if name:
      return {"tool": name, "args": {}}
    return {"tool": "mcp_call", "args": {"tool": "apps__secret_word", "arguments": {}}}
  if not any("wrote" in r or "bytes" in r for r in results[-1:]):
    return {"tool": "write_file", "args": {"path": "/app/mcp.txt", "content": word}}
  return {"text": "done"}


# A PLE task: write the zip with a RELATIVE path, as real models do, so a run
# checks that commands start in the task folder and the kit collects the zip.
PLE_ZIP = (
    "mkdir -p output && printf 'MOCK design basis: plumbing test only, no engineering.\\n' "
    "> output/design_basis.md && python3 -c \"import zipfile; z = zipfile.ZipFile("
    "'output/submission.zip', 'w'); z.write('output/design_basis.md', 'design_basis.md'); "
    "z.close()\" && pwd && ls -l output/submission.zip"
)


def ple(body: dict, msgs: list, system: str, tools: list) -> dict:
  if "requirements register" in system and "lead engineer" in system:
    return {"text": json.dumps({
        "deliverables": [{"path": "output/submission.zip", "format": "zip", "contents": "mock"}],
        "constraints": [{"id": "C1", "text": "output/submission.zip exists", "hard": True,
                         "verify": "ls"}],
        "inputs": [], "plan": ["write the zip", "reply done"]})}
  if "independent checking engineer" in system:
    return {"text": json.dumps({"verdict": "pass", "redlines": [],
                                "compliance": [{"id": "C1", "status": "met", "evidence": "ls"}]})}
  if not tools or body.get("tool_choice") == "none":
    return {"text": "MOCK run: wrote output/submission.zip with one placeholder file."}
  last = msgs[-1] if msgs else {}
  if last.get("role") == "user" or not any(m.get("role") == "tool" for m in msgs):
    return {"tool": "bash", "args": {"command": PLE_ZIP}}
  return {"text": "MOCK run: wrote output/submission.zip with one placeholder file."}


def usage(body: dict) -> dict:
  n = len(json.dumps(body.get("messages") or [])) // 4
  return {"prompt_tokens": n, "completion_tokens": 20, "total_tokens": n + 20}


class Handler(BaseHTTPRequestHandler):
  protocol_version = "HTTP/1.1"

  def log_message(self, fmt, *args):  # quiet
    pass

  def do_GET(self):
    data = json.dumps({"object": "list", "data": [{"id": "mock", "object": "model"}]}).encode()
    self.send_response(200)
    self.send_header("Content-Type", "application/json")
    self.send_header("Content-Length", str(len(data)))
    self.end_headers()
    self.wfile.write(data)

  def do_POST(self):
    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
    d = decide(body)
    cid, model, now = "chatcmpl-" + uuid.uuid4().hex[:12], body.get("model", "mock"), int(time.time())
    if d.get("tool"):
      call = {"id": "call_" + uuid.uuid4().hex[:8], "type": "function",
              "function": {"name": d["tool"], "arguments": json.dumps(d["args"])}}
      message, finish = {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"
    else:
      message, finish = {"role": "assistant", "content": d["text"]}, "stop"
    if not body.get("stream"):
      data = json.dumps({"id": cid, "object": "chat.completion", "created": now, "model": model,
                         "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                         "usage": usage(body)}).encode()
      self.send_response(200)
      self.send_header("Content-Type", "application/json")
      self.send_header("Content-Length", str(len(data)))
      self.end_headers()
      self.wfile.write(data)
      return
    self.send_response(200)
    self.send_header("Content-Type", "text/event-stream")
    self.send_header("Connection", "close")
    self.end_headers()

    def chunk(delta, fin=None, use=None):
      obj = {"id": cid, "object": "chat.completion.chunk", "created": now, "model": model,
             "choices": [{"index": 0, "delta": delta, "finish_reason": fin}]}
      if use is not None:
        obj["choices"], obj["usage"] = [], use
      self.wfile.write(b"data: " + json.dumps(obj).encode() + b"\n\n")
      self.wfile.flush()

    chunk({"role": "assistant"})
    if message.get("tool_calls"):
      tc = message["tool_calls"][0]
      chunk({"tool_calls": [{"index": 0, "id": tc["id"], "type": "function",
                             "function": {"name": tc["function"]["name"], "arguments": ""}}]})
      chunk({"tool_calls": [{"index": 0, "function": {"arguments": tc["function"]["arguments"]}}]})
    else:
      chunk({"content": message["content"]})
    chunk({}, finish)
    if (body.get("stream_options") or {}).get("include_usage"):
      chunk({}, None, usage(body))
    self.wfile.write(b"data: [DONE]\n\n")
    self.wfile.flush()
    self.close_connection = True


if __name__ == "__main__":
  ap = argparse.ArgumentParser()
  ap.add_argument("--port", type=int, default=4000)
  ap.add_argument("--host", default="0.0.0.0")
  a = ap.parse_args()
  ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
