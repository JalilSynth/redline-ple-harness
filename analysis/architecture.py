"""Draws docs/figures/architecture.png, the Redline phase diagram for the writeup."""
import pathlib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

TEXT, TEXT2, LINE = "#191919", "#666666", "#9c9c9c"
MODEL, DET = "#257de0", "#00b894"   # model call vs deterministic step
BOXES = [  # x, label, sub, kind
    (0.6, "0 · Recon", "inventory files,\nlibraries, CLIs", DET),
    (2.5, "1 · Register", "brief → deliverables,\nhard/soft constraints", MODEL),
    (4.4, "2 · Work", "tool loop: bash, files,\ntask MCP · turn budget", MODEL),
    (6.3, "3 · Gate", "exists · non-empty ·\nopens as its format", DET),
    (8.2, "4 · Check", "fresh-context checker\nreads deliverable text", MODEL),
    (10.1, "5 · Stamp", "summary + register\nstatus → final_message", DET),
]
fig, ax = plt.subplots(figsize=(11.5, 3.6), dpi=200)
ax.set_xlim(-0.3, 11.2); ax.set_ylim(0.0, 3.2); ax.axis("off")
W, H, Y = 1.6, 1.15, 1.2
for x, title, sub, kind in BOXES:
    ax.add_patch(FancyBboxPatch((x - W / 2, Y), W, H, boxstyle="round,pad=0.02,rounding_size=0.08",
                                facecolor="white", edgecolor=kind, linewidth=2))
    ax.text(x, Y + H - 0.25, title, ha="center", va="center", fontsize=10, color=TEXT, weight="bold")
    ax.text(x, Y + 0.38, sub, ha="center", va="center", fontsize=7.5, color=TEXT2, linespacing=1.3)
for (x1, *_), (x2, *_) in zip(BOXES, BOXES[1:]):
    ax.add_patch(FancyArrowPatch((x1 + W / 2, Y + H / 2), (x2 - W / 2, Y + H / 2), arrowstyle="-|>",
                                 mutation_scale=12, color=LINE, linewidth=1.4))
# fix loop: check/gate back to work
ax.add_patch(FancyArrowPatch((8.2, Y - 0.02), (4.4, Y - 0.02), connectionstyle="arc3,rad=-0.35", arrowstyle="-|>",
                             mutation_scale=12, color="#ec4647", linewidth=1.4))
ax.text(6.3, 0.2, "redlines (hard/major) → fix round, while the budget allows", ha="center", fontsize=8,
        color="#ec4647")
ax.text(-0.2, 3.0, "Redline: check before you stamp", fontsize=12, color=TEXT, weight="bold")
ax.text(-0.2, 2.68, "One model, six phases. Telemetry tags every model call with its phase.", fontsize=8.5,
        color=TEXT2)
for i, (c, lab) in enumerate([(MODEL, "model call"), (DET, "deterministic, no tokens")]):
    ax.add_patch(FancyBboxPatch((7.6 + i * 1.6, 2.86), 0.22, 0.16, boxstyle="round,pad=0.01",
                                facecolor="white", edgecolor=c, linewidth=2))
    ax.text(7.9 + i * 1.6, 2.94, lab, fontsize=8, color=TEXT2, va="center")
out = pathlib.Path(__file__).resolve().parent.parent / "docs" / "figures" / "architecture.png"
fig.savefig(out, bbox_inches="tight")
print(out)
