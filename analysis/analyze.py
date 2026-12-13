"""Score-vs-cost, failure breakdown and phase-cost figures from eval/run.py runs.

Each run is a folder written by `eval/run.py` (`runs/<name>-<time>/`) holding
`results.json` and one trial folder per task. Give every run a label:

    python analysis/analyze.py \
        --run "gpt-oss-120b · lean=../ple/runs/redline-lean-..." \
        --run "gpt-oss-120b · standard=../ple/runs/redline-std-..." \
        --run "gemma-4-26b · standard=../ple/runs/redline-gemma-..." \
        --prices analysis/prices.json --out docs/figures

Writes `score_vs_cost.png`, `failure_breakdown.png`, `phase_cost.png`,
`summary.csv` and `summary.md` (a table to paste into the writeup).

Cost is measured, not estimated: tokens come from the `usage` messages the
harness reports (`results.json` -> tasks[].tokens), split by phase with the
`redline-telemetry` line Redline logs at the end of every task. Dollars apply
the per-million-token prices in `--prices` (edit them to the provider's current
list prices and say which ones you used).
"""

from __future__ import annotations

import argparse
import csv
import json
import pathlib
import re
from collections import Counter, defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# reference categorical palette, fixed order (validated light-mode steps)
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"
# failure classes, in the order they are stacked; neutral-to-strong ramp, one hue
CLASSES = [
    ("pass", "Passed (score ≥ 0.8)"),
    ("partial", "Partial credit (0.4–0.8)"),
    ("hard", "Hard constraint broken or weak memo (0–0.4)"),
    ("deliverable", "Deliverable missing or invalid"),
    ("budget", "Ran out of turns or time"),
    ("harness", "Harness or model error"),
]
CLASS_COLORS = {"pass": "#00b894", "partial": "#257de0", "hard": "#f2a600",
                "deliverable": "#ee7fac", "budget": "#6a4ce2", "harness": "#ec4647"}
TELEMETRY = re.compile(r"redline-telemetry (\{.*\})")


def style(ax):
  ax.spines[["top", "right"]].set_visible(False)
  ax.spines[["left", "bottom"]].set_color(GRID)
  ax.tick_params(colors=TEXT2, labelsize=9)
  ax.grid(axis="y", color=GRID, linewidth=0.8)
  ax.set_axisbelow(True)


def telemetry_of(run: pathlib.Path, trial: str) -> dict:
  """Finds the redline-telemetry line in a trial's transcript."""
  if not trial:
    return {}
  folder = run / trial
  for f in list((folder / "agent").glob("*.txt")) + list((folder / "agent").glob("*.log")):
    try:
      text = f.read_text(errors="replace")
    except OSError:
      continue
    found = TELEMETRY.findall(text)
    if found:
      try:
        return json.loads(found[-1])
      except json.JSONDecodeError:
        pass
  return {}


def classify(task: dict, tel: dict) -> str:
  s = task.get("score") or 0.0
  if not task.get("measured", True) or task.get("kind") in ("not run", "unmeasured"):
    return "harness"
  if s >= 0.8:
    return "pass"
  if s >= 0.4:
    return "partial"
  status = f"{task.get('status', '')} {task.get('kind', '')}".lower()
  events = " ".join(tel.get("events") or []).lower()
  if "timeout" in status or "turn budget" in events or "time is almost up" in events:
    return "budget"
  if tel.get("gate_failures"):
    return "deliverable"
  if "error" in status and s == 0:
    return "harness"
  return "hard"


def load(spec: str, prices: dict, domains: dict) -> dict:
  label, path = spec.split("=", 1)
  run = pathlib.Path(path)
  res = json.loads((run / "results.json").read_text())
  model = str(res.get("model", "")).split("/")[-1]
  price = prices.get(model, {"input": 0, "cached": 0, "output": 0})
  rows, phase = [], defaultdict(lambda: Counter())
  for t in res["tasks"]:
    tel = telemetry_of(run, t.get("trial", ""))
    tok = t.get("tokens") or {}
    inp, cache, out = tok.get("input", 0) or 0, tok.get("cache", 0) or 0, tok.get("output", 0) or 0
    usd = ((inp - cache) * price["input"] + cache * price.get("cached", price["input"]) + out * price["output"]) / 1e6
    for ph, u in (tel.get("usage") or {}).items():
      phase[ph]["tokens"] += (u.get("input", 0) or 0) + (u.get("output", 0) or 0)
      phase[ph]["calls"] += u.get("calls", 0) or 0
    rows.append({
        "run": label.strip(), "task": t["id"], "domain": domains.get(t["id"], "?"),
        "score": t.get("score") or 0.0, "seconds": t.get("seconds") or 0,
        "input_tokens": inp, "cached_tokens": cache, "output_tokens": out, "usd": usd,
        "turns": tel.get("turns"), "class": classify(t, tel),
    })
  n = len(rows) or 1
  return {
      "label": label.strip(), "model": model, "rows": rows, "phase": phase,
      "score": sum(r["score"] for r in rows) / n,
      "tokens": sum(r["input_tokens"] + r["output_tokens"] for r in rows),
      "usd": sum(r["usd"] for r in rows),
      "hours": sum(r["seconds"] for r in rows) / 3600,
      "judge": res.get("judge_model"),
  }


def pareto(points):
  best, front = -1.0, []
  for x, y, lab in sorted(points):
    if y > best:
      front.append((x, y, lab))
      best = y
  return front


def fig_score_cost(runs, out, xkey):
  fig, ax = plt.subplots(figsize=(7.2, 4.4), dpi=200)
  style(ax)
  models = list(dict.fromkeys(r["model"] for r in runs))
  pts = []
  for r in runs:
    c = SERIES[models.index(r["model"]) % len(SERIES)]
    x = r[xkey]
    ax.scatter([x], [r["score"]], s=70, color=c, edgecolor="white", linewidth=2, zorder=3)
    ax.annotate(r["label"], (x, r["score"]), xytext=(6, 6), textcoords="offset points", fontsize=8, color=TEXT)
    pts.append((x, r["score"], r["label"]))
  front = pareto(pts)
  if len(front) > 1:
    ax.plot([p[0] for p in front], [p[1] for p in front], color=TEXT2, linewidth=1.2, linestyle="--", zorder=2,
            label="Pareto frontier")
  for m in models:  # legend: one entry per model
    ax.scatter([], [], s=70, color=SERIES[models.index(m) % len(SERIES)], label=m)
  ax.legend(frameon=False, fontsize=8, loc="lower right")
  ax.set_xlabel({"usd": "Measured cost of the 29-task dev run (USD)", "tokens": "Tokens used on the dev run"}[xkey],
                color=TEXT2, fontsize=9)
  ax.set_ylabel("Mean dev score (0–1)", color=TEXT2, fontsize=9)
  ax.set_ylim(0, max(0.05, max(r["score"] for r in runs) * 1.25))
  ax.set_xlim(left=0)
  ax.set_title("Score vs. cost on the 29 PLE dev tasks", loc="left", fontsize=11, color=TEXT)
  fig.tight_layout()
  fig.savefig(out / "score_vs_cost.png")
  plt.close(fig)


def fig_failures(run, out):
  domains = sorted({r["domain"] for r in run["rows"]})
  fig, ax = plt.subplots(figsize=(7.2, 3.6), dpi=200)
  style(ax)
  ax.grid(axis="y", visible=False)
  ax.grid(axis="x", color=GRID, linewidth=0.8)
  left = [0] * len(domains)
  for key, name in CLASSES:
    vals = [sum(1 for r in run["rows"] if r["domain"] == d and r["class"] == key) for d in domains]
    if not any(vals):
      continue
    ax.barh(domains, vals, left=left, color=CLASS_COLORS[key], edgecolor="white", linewidth=2, label=name,
            height=0.6)
    for i, v in enumerate(vals):
      if v:
        ax.text(left[i] + v / 2, i, str(v), ha="center", va="center", fontsize=8, color=TEXT)
    left = [a + b for a, b in zip(left, vals)]
  ax.set_xlabel("Dev tasks", color=TEXT2, fontsize=9)
  ax.legend(frameon=False, fontsize=7.5, loc="upper center", bbox_to_anchor=(0.5, -0.22), ncol=3)
  ax.set_title(f"Where the dev tasks fail · {run['label']}", loc="left", fontsize=11, color=TEXT)
  fig.tight_layout()
  fig.savefig(out / "failure_breakdown.png")
  plt.close(fig)


def fig_phase(runs, out):
  phases = ["register", "work", "check", "setup"]
  fig, ax = plt.subplots(figsize=(7.2, 0.6 + 0.5 * len(runs)), dpi=200)
  style(ax)
  ax.grid(axis="y", visible=False)
  labels = [r["label"] for r in runs]
  left = [0.0] * len(runs)
  for i, ph in enumerate(phases):
    vals = []
    for r in runs:
      total = sum(c["tokens"] for c in r["phase"].values()) or 1
      vals.append(100 * r["phase"].get(ph, Counter())["tokens"] / total)
    if not any(vals):
      continue
    ax.barh(labels, vals, left=left, color=SERIES[i], edgecolor="white", linewidth=2, label=ph, height=0.55)
    left = [a + b for a, b in zip(left, vals)]
  ax.set_xlim(0, 100)
  ax.set_xlabel("Share of tokens by phase (%)", color=TEXT2, fontsize=9)
  ax.legend(frameon=False, fontsize=8, ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.35))
  ax.set_title("What the checker costs", loc="left", fontsize=11, color=TEXT)
  fig.tight_layout()
  fig.savefig(out / "phase_cost.png")
  plt.close(fig)


def main():
  ap = argparse.ArgumentParser()
  ap.add_argument("--run", action="append", required=True, help="LABEL=path/to/run")
  ap.add_argument("--prices", default=str(pathlib.Path(__file__).with_name("prices.json")))
  ap.add_argument("--dev-set", default="../ple/eval/dev_set.yaml")
  ap.add_argument("--failures-of", default=None, help="label of the run for the failure figure (default: best)")
  ap.add_argument("--x", default="usd", choices=["usd", "tokens"])
  ap.add_argument("--out", default="docs/figures")
  a = ap.parse_args()
  prices = json.loads(pathlib.Path(a.prices).read_text()) if pathlib.Path(a.prices).exists() else {}
  domains = {}
  if pathlib.Path(a.dev_set).exists():
    tid = None
    for line in pathlib.Path(a.dev_set).read_text().splitlines():
      m = re.match(r"- id: (\S+)", line)
      if m:
        tid = m.group(1)
      m = re.match(r"\s+domain: (.+)", line)
      if m and tid:
        domains[tid] = m.group(1).replace(" engineering", "")
  runs = [load(s, prices, domains) for s in a.run]
  out = pathlib.Path(a.out)
  out.mkdir(parents=True, exist_ok=True)
  fig_score_cost(runs, out, a.x)
  target = next((r for r in runs if r["label"] == a.failures_of), max(runs, key=lambda r: r["score"]))
  fig_failures(target, out)
  fig_phase(runs, out)
  with open(out / "summary.csv", "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(runs[0]["rows"][0].keys()))
    w.writeheader()
    for r in runs:
      w.writerows(r["rows"])
  lines = ["| Run | Mean dev score | Tokens | Cost (USD) | Harness hours | Judge |", "|---|---|---|---|---|---|"]
  for r in runs:
    lines.append(f"| {r['label']} | {r['score']:.3f} | {r['tokens']:,} | {r['usd']:.2f} | {r['hours']:.1f} |"
                 f" {r['judge']} |")
  lines += ["", f"Failure classes ({target['label']}): " + ", ".join(
      f"{name}: {sum(1 for x in target['rows'] if x['class'] == k)}" for k, name in CLASSES)]
  (out / "summary.md").write_text("\n".join(lines) + "\n")
  print("\n".join(lines))


if __name__ == "__main__":
  main()
