# Redline: check before you stamp

**An agent harness for [Physical-Engineering's Last Exam (PLE)](https://github.com/google-research/ple) that works the way an engineering office does: nothing is issued until an independent checker has marked it up against the brief.**

![Redline architecture](docs/figures/architecture.png)

PLE tasks are long, real engineering jobs (settlement checks, cable schedules, IFC site models, plan-review memos) graded on two things that a plain tool-calling loop handles badly:

1. **Hard constraints.** A design item that breaks a single safety or feasibility constraint is capped at 0.4, however good the rest is (`s = 0.4 p + 0.6 G O'`).
2. **Deliverable hygiene.** A memo at the wrong path, a `.docx` that does not open or a zip without the expected file scores zero.

Redline wraps one model in six phases that target exactly those failure modes, and makes every phase measurable.

| Phase | Model call? | What it does |
|---|---|---|
| 0 · Recon | no | Inventories the task files, Python libraries and CLIs in the container, and the paths the brief names |
| 1 · Register | 1 call | Turns the brief into a requirements register: deliverables (path, format, contents) and constraints flagged **hard** or soft, each with how to verify it |
| 2 · Work | loop | The tool-calling loop (bash, files, the task's MCP apps) primed with the recon report and the register, under a turn budget |
| 3 · Gate | no | Each deliverable the brief names exists, is non-empty and opens as its format (OOXML, zip, PDF, JSON, Python, IFC STEP) |
| 4 · Check | 1 call | A checker with a fresh context (none of the worker's reasoning) reads the deliverables' extracted text against the register and returns redlines |
| 5 · Fix | loop | Hard and major redlines go back to the worker; gate and check repeat while the budget allows |
| 6 · Stamp | no | The final message lists each deliverable plus the register with the checker's status, since rubric graders read it beside the files |

Why a *fresh* checker: a model reviewing its own transcript tends to agree with itself. The checker sees only the brief, the register and what is actually in the files, which is also all the grader sees.

## Budget and telemetry

`REDLINE_PROFILE` sets the budget, and every piece can be switched off for ablations:

| Profile | Worker turns | Checker rounds |
|---|---|---|
| `lean` | 80 | 0 (gate only) |
| `standard` (submitted) | 200 | 1 |
| `deep` | 400 | 2 |

Overrides: `REDLINE_MAX_TURNS`, `REDLINE_CHECK_ROUNDS`, `REDLINE_RECON=0`, `REDLINE_REGISTER=0`, `REDLINE_GATE=0`.

Each model call is tagged with its phase, and at the end of every task Redline logs one `redline-telemetry {...}` line (tokens and calls per phase, turns, gate failures, events). [`analysis/analyze.py`](analysis/analyze.py) joins it with `results.json` from `eval/run.py` to draw the score-vs-cost curve, the failure breakdown by discipline and the token share of each phase.

## Layout

```
submission.yaml        model, build and serve commands (google-cloud/gpt-oss-120b, profile standard)
serve.py               entry point: WebSocket server on $PORT
harness.py             Redline phases, budget governor, telemetry
engine.py              the custom-openai reference loop from google-research/ple, unchanged (Apache-2.0)
taskbridge.py          PLE serve protocol (from google-research/ple)
analysis/              score-vs-cost, failure breakdown, phase cost, architecture figure, prices
proxy/                 LiteLLM config that serves google-cloud model names from open weights you run locally
tests/                 unit tests, a scripted mock model and a small stand-in evaluator
artifacts/             dev-set outputs exported by eval/run.py (never edited by hand)
```

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/), the PLE kit and access to the [dev-set dataset](https://huggingface.co/datasets/google/physical-engineerings-last-exam).

```bash
git clone https://github.com/google-research/ple && cd ple
uv tool install harbor==0.20.0 --with websockets
# model access: Google's kit/model_proxy (Vertex AI), or proxy/start-local.sh for open weights you serve
uv run python -m kit check ../redline --env-file local.env
uv run python eval/run.py ../redline --env-file local.env
```

Offline tests (no model, no key):

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q tests
```

## Fair play

Redline never reads graders, reference files or its own `artifacts/`, never branches on task ids, and calls only the model declared in `submission.yaml`. The checker is a second call to that same model.

## License

Apache-2.0 (see [LICENSE](LICENSE) and [NOTICE](NOTICE)). The writeup and figures are CC BY 4.0.
