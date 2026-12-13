"""Keyed OpenAI-compatible gate in front of a local model server (runs in the Kaggle notebook).

Checks `Authorization: Bearer $GATE_KEY`, rewrites the google-cloud model names the PLE kit sends
(`gemma-4-26b`, `gemma-4-26b-judge`) to the local server's model tag, and streams the answer back.

    GATE_KEY=... UPSTREAM=http://127.0.0.1:11434/v1 MODEL_TAG=gemma4:26b SERVED=gemma-4-26b python gate.py
"""

import json
import os

from aiohttp import ClientSession, ClientTimeout, web

KEY = os.environ["GATE_KEY"]
UPSTREAM = os.environ.get("UPSTREAM", "http://127.0.0.1:11434/v1").rstrip("/")
TAG = os.environ.get("MODEL_TAG", "gemma4:26b")
SERVED = [s.strip() for s in os.environ.get("SERVED", "gemma-4-26b").split(",") if s.strip()]
NAMES = set(SERVED) | {s + "-judge" for s in SERVED}
PORT = int(os.environ.get("GATE_PORT", "8090"))
HOP = {"host", "content-length", "transfer-encoding", "connection", "authorization", "accept-encoding"}
STATS = {"requests": 0, "refused": 0, "errors": 0}


async def models(request):
  if request.headers.get("Authorization") != f"Bearer {KEY}":
    return web.json_response({"error": "unauthorized"}, status=401)
  return web.json_response({"object": "list", "data": [{"id": n, "object": "model"} for n in sorted(NAMES)]})


async def health(_):
  return web.json_response({"ok": True, **STATS})


async def proxy(request):
  if request.headers.get("Authorization") != f"Bearer {KEY}":
    STATS["refused"] += 1
    return web.json_response({"error": "unauthorized"}, status=401)
  body = await request.read()
  try:
    data = json.loads(body or b"{}")
    if data.get("model") in NAMES:
      data["model"] = TAG
    body = json.dumps(data).encode()
  except json.JSONDecodeError:
    pass
  STATS["requests"] += 1
  headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
  headers["Content-Type"] = "application/json"
  session: ClientSession = request.app["client"]
  try:
    async with session.post(f"{UPSTREAM}/{request.match_info['tail']}", data=body, headers=headers) as up:
      out = web.StreamResponse(status=up.status, headers={
          "Content-Type": up.headers.get("Content-Type", "application/json")})
      await out.prepare(request)
      async for chunk in up.content.iter_any():
        await out.write(chunk)
      await out.write_eof()
      return out
  except Exception as exc:  # upstream down or reset
    STATS["errors"] += 1
    return web.json_response({"error": f"upstream: {type(exc).__name__}: {exc}"}, status=502)


async def start(app):
  app["client"] = ClientSession(timeout=ClientTimeout(total=None, sock_read=1800))


async def stop(app):
  await app["client"].close()


app = web.Application(client_max_size=64 * 2**20)
app.on_startup.append(start)
app.on_cleanup.append(stop)
app.router.add_get("/health", health)
app.router.add_get("/v1/models", models)
app.router.add_post("/v1/{tail:.*}", proxy)

if __name__ == "__main__":
  web.run_app(app, host="0.0.0.0", port=PORT, print=None)
