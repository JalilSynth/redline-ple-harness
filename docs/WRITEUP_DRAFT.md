<!--
Kaggle Writeup draft. Limit: 2,000 words. Put the 40-character commit hash at the very top.
Figures required: architecture, measured score vs cost, failure breakdown over the 29 dev tasks. Add a cover image.
Every {PLACEHOLDER} is filled from analysis/analyze.py output (docs/figures/summary.md) after the real runs.
Do not publish any number that did not come from a run.
-->

**Commit:** `{40-CHARACTER COMMIT HASH}` · **Repo:** https://github.com/JalilSynth/{REPO} · **Model:** `google-cloud/gemma-4-26b` · **License:** Apache-2.0 (code), CC BY 4.0 (writeup)

# Redline: check before you stamp

## TL;DR

Engineering offices never issue a calculation package straight from the designer's desk: a checker marks it up in red against the brief, and only then is it stamped. Redline puts one model through that same workflow (register the requirements, design, gate the files, independent check, fix, stamp) and measures what each step costs. On the 29 PLE dev tasks it scores **{SCORE_STD}** with Gemma 4 26B A4B at **{USD_STD} USD** for the whole run, against **{SCORE_LEAN}** at **{USD_LEAN}** without the checker. The same harness with no changes scores **{SCORE_M2}** on {MODEL_2}.

## 1. The problem a plain loop gets wrong

PLE scores constraint-graded items as `s = 0.4 p + 0.6 G O'`. `G` is 1 only if every hard (safety or feasibility) constraint holds, so a design that breaks one is capped at 0.4. On top of that, a deliverable that is missing, misplaced or unreadable scores zero. The PLE paper reports that the best configuration met 91% of individual constraints but only 41.3% of its deliverables passed every hard check. That gap is the target: an agent loses most of its score on the last few percent of constraints and on file hygiene, not on the bulk of the engineering.

So Redline does not try to make the model smarter. It changes the workflow around it so that hard constraints are written down before the design starts, files are verified by code, and a reviewer who did not do the work looks for what is wrong.

## 2. Architecture

![architecture](figures/architecture.png)

- **Recon (no tokens).** A Python script inventories the task files, the libraries and CLIs present (openpyxl, python-docx, pdftotext, ifcopenshell...) and the paths named in the brief. {RESULT: how many tasks had a library the model would otherwise have tried to install}.
- **Register (1 call).** The brief becomes JSON: deliverables (path, format, contents) and up to 30 constraints, each flagged hard or soft with how to verify it. It goes into the worker's system prompt, so it survives context compaction.
- **Work (loop).** The reference tool loop (bash, read/write/edit, task MCP apps, streaming, compaction, deadline handling), under a turn budget.
- **Gate (no tokens).** Every deliverable the brief names must exist, be non-empty and open as its format. Paths only the register invented are ignored, so the gate never sends the worker after files nobody asked for.
- **Check (1 call, fresh context).** The checker sees the brief, the register and the text extracted from the deliverables (docx, xlsx, pdf and zip contents included), and none of the worker's reasoning. It returns redlines with a severity, plus a compliance status per constraint.
- **Fix and stamp.** Hard and major redlines go back to the worker. The final message lists every file and the register with the checker's statuses, because rubric graders read it beside the files.

Every model call is tagged with its phase and logged, which is what makes Sections 4 and 5 possible.

## 3. Engineering reasoning

{2–3 concrete examples from the transcripts, each one paragraph. Template:}

- **{task id} ({discipline}).** The register listed {hard constraint, e.g. "allowable bearing pressure ≤ 150 kPa under service loads"}. The first draft {what went wrong}. The checker's redline: "{quote}". After the fix round, {result and score change}.
- {a case where the checker was wrong or noisy, and what it cost}
- {a case the gate caught: e.g. a .docx written as plain text, a zip missing submission/…}

## 4. Efficiency and scaling: score vs. cost

![score vs cost](figures/score_vs_cost.png)

{Paste docs/figures/summary.md table here.} Prices used: gemma-4-26b {Vertex AI list price} USD per million input/output tokens (Vertex AI list price, {date}). Judge: {judge model and why}.

![phase cost](figures/phase_cost.png)

- The register costs {x}% of tokens and the checker {y}%; the worker loop is {z}%.
- Going from `lean` to `standard` adds {Δ cost} for {Δ score}. Going to `deep` adds {…} for {…}: {diminishing returns or not}.
- Turn budget: {fraction of tasks that hit it; what happened to their score}.

## 5. Failure analysis

![failure breakdown](figures/failure_breakdown.png)

| Failure class | Tasks | What it looks like | What Redline does about it |
|---|---|---|---|
| Deliverable missing or invalid | {n} | {e.g. IFC without END-ISO-10303-21} | gate + fix round |
| Hard constraint broken | {n} | {…} | register + checker |
| Weak memo (rubric) | {n} | {…} | stamp: register in the final message |
| Ran out of turns or time | {n} | {…} | budget governor |
| Harness or model error | {n} | {…} | {…} |

Ablation on {10} tasks ({list}), {model}:

| Variant | Mean score | Tokens |
|---|---|---|
| full (`standard`) | {…} | {…} |
| no register (`REDLINE_REGISTER=0`) | {…} | {…} |
| no checker (`REDLINE_CHECK_ROUNDS=0`) | {…} | {…} |
| no gate (`REDLINE_GATE=0`) | {…} | {…} |

{What the ablation says, honestly, including any component that did not help.}

## 6. Cross-model generalizability

Same code, same prompts, only `model_api` changed.

| Model | Mean dev score | Cost | Notes |
|---|---|---|---|
| gemma-4-26b (submitted) | {…} | {…} | {…} |
| {MODEL_2} | {…} | {…} | {e.g. register JSON parse failures, tool-call format issues} |

{Which phases transfer and which depend on the model, e.g. weaker models benefit more from the gate.}

## 7. Limits and honest notes

- Local dev judge: {judge}. The leaderboard judge is Claude Opus 5.5, so rubric scores here are approximate.
- {If any dev run used a self-hosted copy of the open weights served under the google-cloud name, say so here: server, quantization, and that Stage 2 uses Google's endpoint.}
- The checker shares the worker's model, so it shares its blind spots; it catches omissions and contradictions far more often than wrong engineering.

## 8. Reproduce

```bash
git clone https://github.com/google-research/ple && cd ple
uv run python -m kit check ../{REPO} --env-file local.env
uv run python eval/run.py ../{REPO} --env-file local.env
python ../{REPO}/analysis/analyze.py --run "gemma-4-26b · standard=runs/<run>" --out ../{REPO}/docs/figures
```
