"""Builds kaggle_model_server.ipynb (the Kaggle notebook that serves the dev model for free)."""
import json, pathlib
here = pathlib.Path(__file__).parent
gate = (here / "gate.py").read_text()
cells = []
def md(s): cells.append({"cell_type": "markdown", "metadata": {}, "source": s})
def code(s): cells.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": s})

md("""# Redline · free model server for PLE dev runs

Serves **Gemma 4 26B A4B** (open weights, 4-bit) on Kaggle's free 2×T4 GPUs behind a keyed gate and a
Cloudflare quick tunnel, and publishes the tunnel URL to a private ntfy.sh topic. The eval VM's
`free-tier/forwarder.py` follows that topic, so `eval/run.py` always sees the same `http://localhost:4000`.

**Settings:** Accelerator **GPU T4 ×2**, Internet **on** (needs a phone-verified Kaggle account).
**Secrets** (Add-ons → Secrets): `MODEL_PROXY_KEY` (the same random key as in the VM's `local.env`) and
`NTFY_TOPIC` (a long random string, e.g. `redline-` + 24 random characters).

Run it with **Save Version → Save & Run All (Commit)**: it keeps serving in the background for at most `RUN_HOURS`,
and stops earlier once `IDLE_STOP_MIN` pass with no request, so an idle server does not burn GPU quota. Start a new version when it ends; the VM picks up
the new URL by itself.

This serves the open weights under the name `gemma-4-26b`, as `docs/models.md` of google-research/ple allows
for local runs; the writeup must disclose the server (Ollama) and the 4-bit quantization.""")

code("""import os
MODEL_TAG = os.environ.get("MODEL_TAG", "gemma4:26b")     # Ollama tag (second model for cross-model runs: e.g. gpt-oss:20b)
SERVED = os.environ.get("SERVED", "gemma-4-26b")           # the google-cloud name the kit asks for
CONTEXT = 65536                                            # matches COMPACT_AT_TOKENS 40000 + 16000 output in submission.yaml
PARALLEL = 2                                               # concurrent requests (worker + judge)
RUN_HOURS = 4.5                                            # hard cap: the notebook ends (and frees the GPU) after this
IDLE_STOP_MIN = 40                                         # ...or this long after the last request, once runs have started

from kaggle_secrets import UserSecretsClient
_s = UserSecretsClient()
KEY = _s.get_secret("MODEL_PROXY_KEY")
TOPIC = _s.get_secret("NTFY_TOPIC")
assert len(KEY) >= 16 and len(TOPIC) >= 16, "use long random values for both secrets"
!nvidia-smi --query-gpu=name,memory.total --format=csv""")

code("""# Ollama (no root password needed on Kaggle)
!apt-get install -y -qq zstd > /dev/null 2>&1 || (apt-get update -qq > /dev/null && apt-get install -y -qq zstd > /dev/null)  # the installer needs zstd
!curl -fsSL https://ollama.com/install.sh | sh > /tmp/ollama-install.log 2>&1; tail -2 /tmp/ollama-install.log
!command -v ollama || (echo "Ollama did not install:"; cat /tmp/ollama-install.log; exit 1)
import subprocess, time, requests
env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434", OLLAMA_MODELS="/tmp/ollama-models",
           OLLAMA_CONTEXT_LENGTH=str(CONTEXT), OLLAMA_NUM_PARALLEL=str(PARALLEL), OLLAMA_KEEP_ALIVE="-1",
           OLLAMA_FLASH_ATTENTION="1")
ollama = subprocess.Popen(["ollama", "serve"], env=env, stdout=open("/tmp/ollama.log", "w"), stderr=subprocess.STDOUT)
for _ in range(60):
    try:
        requests.get("http://127.0.0.1:11434/api/version", timeout=2); break
    except Exception:
        time.sleep(1)
print(requests.get("http://127.0.0.1:11434/api/version").json())
!OLLAMA_HOST=127.0.0.1:11434 ollama pull {MODEL_TAG} 2>&1 | tail -1""")

code("""# Self-test: the kit needs tool calls in streamed AND non-streamed replies
import json
tools = [{"type": "function", "function": {"name": "bash", "description": "Run a shell command",
          "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}]
msgs = [{"role": "user", "content": "List the files in /app using the bash tool."}]
t = time.time()
r = requests.post("http://127.0.0.1:11434/v1/chat/completions", timeout=600,
                  json={"model": MODEL_TAG, "messages": msgs, "tools": tools}).json()
print("non-stream:", json.dumps(r["choices"][0]["message"].get("tool_calls"))[:300], f"{time.time()-t:.0f}s")
with requests.post("http://127.0.0.1:11434/v1/chat/completions", stream=True, timeout=600,
                   json={"model": MODEL_TAG, "messages": msgs, "tools": tools, "stream": True}) as s:
    streamed = "".join(line.decode() for line in s.iter_lines() if line)
print("stream has a tool call:", '"tool_calls"' in streamed)
assert r["choices"][0]["message"].get("tool_calls") and '"tool_calls"' in streamed, \\
    "No tool calls: update Ollama or switch to llama.cpp (see the last cell)"
!nvidia-smi --query-gpu=memory.used,memory.total --format=csv""")

code("%%writefile /tmp/gate.py\n" + gate)

code("""gate = subprocess.Popen(["python", "/tmp/gate.py"], stdout=open("/tmp/gate.log", "w"), stderr=subprocess.STDOUT,
                        env=dict(os.environ, GATE_KEY=KEY, UPSTREAM="http://127.0.0.1:11434/v1",
                                 MODEL_TAG=MODEL_TAG, SERVED=SERVED, GATE_PORT="8090"))
time.sleep(3)
print(requests.get("http://127.0.0.1:8090/v1/models", headers={"Authorization": f"Bearer {KEY}"}).json())
print("without key:", requests.get("http://127.0.0.1:8090/v1/models").status_code)""")

code("""# Cloudflare quick tunnel (no account) and publish its URL to the private ntfy topic
!curl -fsSL -o /tmp/cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 && chmod +x /tmp/cloudflared
import re
tunnel = subprocess.Popen(["/tmp/cloudflared", "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8090"],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
URL = None
for line in tunnel.stdout:
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", line)
    if m:
        URL = m.group(0); break
import threading
threading.Thread(target=lambda: [None for _ in tunnel.stdout], daemon=True).start()   # keep draining logs
def publish():
    requests.post(f"https://ntfy.sh/{TOPIC}", data=URL.encode(), timeout=20)
time.sleep(5)
publish()
print("published the tunnel to the topic; check from the VM with: curl -s localhost:4000/status")
# a new quick-tunnel hostname can take a minute or two to resolve: retry instead of failing the commit
for attempt in range(24):
    try:
        print(requests.get(f"{URL}/v1/models", headers={"Authorization": f"Bearer {KEY}"}, timeout=60).json()); break
    except Exception as exc:
        print("tunnel not reachable yet:", type(exc).__name__, flush=True); time.sleep(10)""")

code("""# Keep serving until RUN_HOURS, or until IDLE_STOP_MIN pass without a request after runs started;
# re-publish the URL and log health every 5 minutes. When this cell ends the commit ends and the GPU is freed.
end = time.time() + RUN_HOURS * 3600
seen, last_change = 0, time.time()
while time.time() < end:
    try:
        publish()
        h = requests.get("http://127.0.0.1:8090/health", timeout=10).json()
        if h.get("requests", 0) != seen:
            seen, last_change = h.get("requests", 0), time.time()
        elif seen > 1 and time.time() - last_change > IDLE_STOP_MIN * 60:
            print(time.strftime("%H:%M"), f"no request for {IDLE_STOP_MIN} min: stopping", flush=True); break
        up = requests.get(f"{URL}/v1/models", headers={"Authorization": f"Bearer {KEY}"}, timeout=60).status_code
        print(time.strftime("%H:%M"), h, "tunnel", up, flush=True)
        if ollama.poll() is not None or gate.poll() is not None or tunnel.poll() is not None:
            print("a server process stopped; see /tmp/*.log", flush=True); break
    except Exception as exc:
        print(time.strftime("%H:%M"), "check failed:", exc, flush=True)
    time.sleep(300)
print(time.strftime("%H:%M"), "done after", seen, "requests", flush=True)
!tail -5 /tmp/gate.log /tmp/ollama.log""")

md("""### Fallback: llama.cpp instead of Ollama
Only if the self-test finds no tool calls. Build llama.cpp with CUDA (about 10 minutes), then serve the same
weights from Hugging Face and point the gate's `UPSTREAM` at port 8080 with `MODEL_TAG` set to the alias:

```bash
git clone --depth 1 https://github.com/ggml-org/llama.cpp /tmp/llama.cpp
cmake -S /tmp/llama.cpp -B /tmp/llama.cpp/build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=75 && cmake --build /tmp/llama.cpp/build -j --target llama-server
/tmp/llama.cpp/build/bin/llama-server -hf unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q4_K_M --jinja -c 131072 -np 2 --kv-unified \\
  -ngl 999 --alias gemma4:26b --host 127.0.0.1 --port 8080
```""")

nb = {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
      "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}
for c in nb["cells"]:
    src = c["source"]; lines = src.split("\n")
    c["source"] = [l + "\n" for l in lines[:-1]] + [lines[-1]]
(here / "kaggle_model_server.ipynb").write_text(json.dumps(nb, indent=1))
print("ok")
