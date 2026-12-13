"""A small stand-in for the PLE evaluator, for offline protocol tests.

It starts a throwaway Docker container as the "task container", opens a
WebSocket to a running Redline server, sends one task, and executes the
harness's exec / read_file / write_file / http requests in that container,
following docs/protocol.md of google-research/ple. The real kit (`python -m
kit check`) remains the reference; this exists for machines where the kit's
sandbox cannot be built, and for fast iteration.

    python tests/fake_evaluator.py --url ws://127.0.0.1:8765 --task smoke
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import subprocess
import sys
import uuid

import websockets

TASKS = {
    "smoke": (
        "Create a file named `hello.txt` in the current working directory (`/app`) whose entire content is the"
        " single line:\n\nHELLO\n\nDo not create any other files. When the file exists, reply with the word done"
        " and stop.",
        "/app/hello.txt",
        "HELLO\n",
    ),
}


def dexec(cid: str, command: str, timeout: int) -> dict:
  try:
    p = subprocess.run(["docker", "exec", "-w", "/app", cid, "bash", "-c", command],
                       capture_output=True, timeout=timeout)
    out = (p.stdout + p.stderr).decode("utf-8", "replace")
    return {"exit_code": p.returncode, "output": out[-100_000:], "truncated": len(out) > 100_000,
            "timed_out": False}
  except subprocess.TimeoutExpired:
    return {"exit_code": 124, "output": "", "truncated": False, "timed_out": True}


def path_of(p: str) -> str:
  return p if p.startswith("/") else "/app/" + p


async def main() -> int:
  ap = argparse.ArgumentParser()
  ap.add_argument("--url", required=True)
  ap.add_argument("--task", default="smoke", choices=sorted(TASKS))
  ap.add_argument("--image", default="python:3.12-slim")
  ap.add_argument("--timeout", type=int, default=600)
  a = ap.parse_args()
  instruction, target, expected = TASKS[a.task]
  cid = subprocess.run(["docker", "run", "-d", "--rm", "--network", "none", a.image, "sleep", "3600"],
                       capture_output=True, text=True, check=True).stdout.strip()
  subprocess.run(["docker", "exec", cid, "mkdir", "-p", "/app"], check=True)
  log, usage, final = [], [], None
  try:
    async with websockets.connect(a.url, max_size=16 * 2**20, ping_interval=None) as ws:
      await ws.send(json.dumps({
          "type": "task", "protocol": 1, "session": uuid.uuid4().hex[:16], "instruction": instruction,
          "workdir": "/app", "mcp_servers": [],
          "limits": {"agent_timeout_sec": a.timeout, "exec_timeout_sec": 600, "max_output_bytes": 100000,
                     "max_write_bytes": 10000000}}))
      async for raw in ws:
        m = json.loads(raw)
        t = m.get("type")
        if t == "log":
          log.append(m["text"])
          continue
        if t == "usage":
          usage.append(m)
          continue
        if t in ("done", "error"):
          final = m
          break
        rid = m.get("id")
        if t == "exec":
          res = await asyncio.to_thread(dexec, cid, m["command"], int(m.get("timeout_sec") or 120))
        elif t == "read_file":
          r = await asyncio.to_thread(dexec, cid, f"base64 -w0 '{path_of(m['path'])}'", 60)
          ok = r["exit_code"] == 0
          data = base64.b64decode(r["output"]) if ok else b""
          res = {"ok": ok, "content_b64": base64.b64encode(data).decode(), "size": len(data),
                 "truncated": False, **({} if ok else {"error": r["output"][:300]})}
        elif t == "write_file":
          p = path_of(m["path"])
          op = ">>" if m.get("append") else ">"
          r = await asyncio.to_thread(
              dexec, cid, f"mkdir -p \"$(dirname '{p}')\" && echo {m['content_b64']} | base64 -d {op} '{p}'"
              f" && stat -c %s '{p}'", 60)
          res = {"ok": r["exit_code"] == 0, "size": int((r["output"].split() or ["0"])[-1] or 0)
                 if r["exit_code"] == 0 else 0}
        else:
          res = {"ok": False, "error": f"unsupported request type {t!r} in the fake evaluator"}
        await ws.send(json.dumps({"type": "result", "id": rid, **res}))
    got = dexec(cid, f"cat '{target}'", 30)["output"]
    files = dexec(cid, "ls -A /app", 30)["output"].split()
  finally:
    subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
  print("--- log ---")
  print("\n".join(log))
  print("--- usage messages:", len(usage), "tokens in/out:", sum(u.get("input_tokens", 0) for u in usage),
        sum(u.get("output_tokens", 0) for u in usage))
  print("--- final:", json.dumps(final)[:1500])
  passed = got == expected and files == [target.rsplit("/", 1)[1]] and final and final.get("type") == "done"
  print("PASS" if passed else f"FAIL (file={got!r}, files={files})")
  return 0 if passed else 1


if __name__ == "__main__":
  sys.exit(asyncio.run(main()))
