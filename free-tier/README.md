# Running the PLE dev set at $0

The dev set needs two things: a model that speaks the OpenAI API with tool calls, and a Linux machine with
Docker that has about 6 CPUs and 16 GB of RAM free per task. This folder gets both for free:

```
 Kaggle notebook (2×T4, free GPU quota)          Google Cloud VM (free-trial credit, no GPU)
 ollama: gemma4:26b (4-bit)                      eval/run.py + Docker task containers
   └─ gate.py (key check, name rewrite)            └─ Redline serve container ──┐
        └─ cloudflared quick tunnel  ──https──>  forwarder.py :4000  <─────────┘ (and the judge)
              URL published to a private ntfy.sh topic ──────────┘ (followed automatically)
```

| File | Where it runs | What it does |
|---|---|---|
| `kaggle_model_server.ipynb` | Kaggle | Installs Ollama, pulls the model, self-tests tool calls, starts the gate and the tunnel, publishes the URL, keeps serving for 11.5 h |
| `gate.py` | Kaggle | Checks `Authorization: Bearer <key>` and maps `gemma-4-26b` / `gemma-4-26b-judge` to the Ollama tag |
| `forwarder.py` | VM | Stable `http://localhost:4000` that follows the newest tunnel URL on the topic |
| `vm_setup.sh` | VM | Docker, uv, Harbor, the PLE kit, this repo, `local.env` and the forwarder as a service |
| `make_notebook.py` | anywhere | Rebuilds the notebook from `gate.py` |

## Steps

1. **Secrets.** Make two long random strings: a key (`openssl rand -hex 24`) and a topic name
   (`redline-` + `openssl rand -hex 12`). Keep them private.
2. **Kaggle.** Import `kaggle_model_server.ipynb`, set Accelerator *GPU T4 ×2* and Internet *on*, add the
   secrets `MODEL_PROXY_KEY` and `NTFY_TOPIC`, then *Save Version → Save & Run All*.
3. **VM** (Cloud Shell, once):
   ```bash
   gcloud compute instances create ple-runner --zone=us-central1-a --machine-type=e2-standard-8 \
     --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
     --boot-disk-size=250GB --boot-disk-type=pd-balanced
   gcloud compute ssh ple-runner --zone=us-central1-a
   curl -fsSLO https://raw.githubusercontent.com/JalilSynth/redline-ple-harness/main/free-tier/vm_setup.sh
   bash vm_setup.sh <topic> <key> <hf-token>     # then log out and back in
   ```
4. **Check:** `curl -s localhost:4000/status` shows the tunnel URL, then from `~/ple`:
   `uv run python -m kit check ../redline-ple-harness --env-file local.env`.
5. **Run** one task first, then all 29 (`eval/run.py` resumes per task; re-run the unfinished ones with
   `--tasks` after a notebook restart):
   ```bash
   uv run python eval/run.py ../redline-ple-harness --env-file local.env --tasks wind-diaphragm-shear
   nohup uv run python eval/run.py ../redline-ple-harness --env-file local.env > run.log 2>&1 &
   ```
6. **Stop the VM** when nothing is running: `gcloud compute instances stop ple-runner --zone=us-central1-a`.

## Without a VM: GitHub Actions

`.github/workflows/ple-dev.yml` runs the kit on GitHub's free runners for public repositories
(4 CPUs, 16 GB RAM, Docker), one task per job, against the same Kaggle notebook.

1. Add three repository secrets (Settings → Secrets and variables → Actions): `MODEL_PROXY_KEY` and
   `NTFY_TOPIC` (the same values as the Kaggle secrets) and `HF_TOKEN`.
2. **Prep** (no GPU spent): Actions → *ple-dev* → *Run workflow* with `mode=prep`. It frees disk, installs the
   kit, builds the entry and downloads the task, so it checks the secrets and the runner before any model run.
3. **Run**: start the Kaggle notebook, wait until it serves, then run with `mode=run` and a task list (or
   `all`). Each job uploads its run; the *merge* job imports every run with `kit artifacts --from` and uploads
   `merged-artifacts`, which you unpack into `artifacts/` and commit.

Runner limits: disk is not one (a test runner had 87 GB free, 120 GB after the cleanup step), 16 GB of
RAM (the workflow adds 8 GB of swap for the largest task), and 6 hours per job, the same as the task time limit,
so a task that uses all 6 hours plus its image build is cut off and has to be re-run.

## Limits to know

- Kaggle gives about 30 GPU hours a week and 12 hours per session; one dev run takes several sessions.
- Cloudflare quick tunnels have no uptime guarantee and return 524 if a reply does not start within about
  125 s. The harness streams every call; judge calls that fail are re-graded with `eval/run.py --regrade`.
- The VM credit covers compute only; nothing here calls a paid API.
- Disclose in the writeup that dev artifacts came from Gemma 4 26B A4B at 4 bits served by Ollama, with the
  same model as local judge, and that Stage 2 uses Google's endpoint.
