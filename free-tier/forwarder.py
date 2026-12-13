"""Stable local model endpoint on the eval VM that follows the Kaggle notebook's tunnel.

The Kaggle notebook publishes its current https tunnel URL to an ntfy.sh topic every few minutes.
This forwarder listens on 0.0.0.0:4000 (what MODEL_PROXY_URL and JUDGE_BASE_URL point at), looks up the
newest URL on that topic, and streams every /v1/... request to it. When the notebook restarts with a new
URL, the forwarder picks it up by itself; while no notebook is up it answers 503, which the harness and
eval/run.py retry.

    NTFY_TOPIC=<secret topic> python forwarder.py          # or FORWARD_TO=https://x.trycloudflare.com
"""

import asyncio
import json
import os
import time

from aiohttp import ClientSession, ClientTimeout, web

TOPIC = os.environ.get("NTFY_TOPIC", "")
FIXED = os.environ.get("FORWARD_TO", "").rstrip("/")
PORT = int(os.environ.get("FORWARDER_PORT", "4000"))
HOP = {"host", "content-length", "transfer-encoding", "connection", "accept-encoding"}
STATE = {"url": FIXED, "checked": 0.0}


async def current(session, force=False):
  if FIXED:
    return FIXED
  if not force and STATE["url"] and time.time() - STATE["checked"] < 60:
    return STATE["url"]
  try:
    async with session.get(f"https://ntfy.sh/{TOPIC}/json?poll=1&since=24h",
                           timeout=ClientTimeout(total=20)) as r:
      urls = [json.loads(line).get("message", "") for line in (await r.text()).splitlines() if line.strip()]
    urls = [u.strip() for u in urls if u.strip().startswith("https://")]
    if urls:
      if urls[-1] != STATE["url"]:
        print(f"forwarder: model endpoint is now {urls[-1]}", flush=True)
      STATE["url"] = urls[-1]
  except Exception as exc:
    print(f"forwarder: ntfy lookup failed: {exc}", flush=True)
  STATE["checked"] = time.time()
  return STATE["url"]


async def forward(request):
  session: ClientSession = request.app["client"]
  body = await request.read()
  headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP}
  for attempt in range(2):
    base = await current(session, force=attempt > 0)
    if not base:
      return web.json_response({"error": "no model endpoint published yet"}, status=503)
    try:
      async with session.request(request.method, f"{base}/v1/{request.match_info['tail']}", data=body or None,
                                 headers=headers) as up:
        if up.status in (502, 530) and attempt == 0:  # tunnel gone: look for a new URL once
          continue
        out = web.StreamResponse(status=up.status, headers={
            "Content-Type": up.headers.get("Content-Type", "application/json")})
        await out.prepare(request)
        async for chunk in up.content.iter_any():
          await out.write(chunk)
        await out.write_eof()
        return out
    except Exception as exc:
      if attempt == 0:
        continue
      return web.json_response({"error": f"model endpoint unreachable: {exc}"}, status=503)
  return web.json_response({"error": "model endpoint unavailable"}, status=503)


async def status(request):
  return web.json_response({"endpoint": await current(request.app["client"]), "topic_set": bool(TOPIC)})


async def start(app):
  app["client"] = ClientSession(timeout=ClientTimeout(total=None, sock_read=1800))


async def stop(app):
  await app["client"].close()


app = web.Application(client_max_size=64 * 2**20)
app.on_startup.append(start)
app.on_cleanup.append(stop)
app.router.add_get("/status", status)
app.router.add_route("*", "/v1/{tail:.*}", forward)

if __name__ == "__main__":
  if not (TOPIC or FIXED):
    raise SystemExit("set NTFY_TOPIC (or FORWARD_TO)")
  web.run_app(app, host="0.0.0.0", port=PORT, print=None)
