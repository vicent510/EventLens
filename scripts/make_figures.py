"""Render the result figures and Markdown tables of a published EventLens run.

Usage:
    python scripts/make_figures.py artifacts/<run_id>/report.json --out docs/assets --prefix demo

Writes ``<prefix>-recall-{light,dark}.svg`` and ``<prefix>-gru-{light,dark}.svg`` and prints
Markdown tables that can be pasted into the documentation. Requires matplotlib
(``pip install -e .[dev]``).
"""
import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

DETECTORS = {
    "fusion": "Fusion (boosting)",
    "priority": "Combined priority",
    "behavior": "New-destination bursts",
    "isolation_forest": "Isolation Forest",
    "graphsage": "Temporal GraphSAGE",
    "rarity": "Historical rarity (rule)",
}
THEMES = {
    "light": {"surface": "#ffffff", "text": "#191919", "muted": "#666666", "grid": "#e6e6e6",
              "series": ("#257de0", "#f47230"), "neutral": "#b3b3b3"},
    "dark": {"surface": "#0d1117", "text": "#efefef", "muted": "#9c9c9c", "grid": "#2a2f36",
             "series": ("#338ced", "#e76624"), "neutral": "#6b6b6b"},
}


def expected(value):
    return f"{value:.2f}" if value < 1 else f"{value:.1f}"


def rows_for(report, metric, phase, budget):
    rows = {row["detector"]: row for row in report[metric] if row["phase"] == phase and row["budget"] == budget}
    return [(name, rows[name]) for name in DETECTORS if name in rows]


def style(axis, theme):
    axis.set_facecolor(theme["surface"])
    for side in ("top", "right", "left"):
        axis.spines[side].set_visible(False)
    axis.spines["bottom"].set_color(theme["grid"])
    axis.tick_params(colors=theme["muted"], length=0, labelsize=9)
    axis.xaxis.grid(True, color=theme["grid"], linewidth=0.8)
    axis.set_axisbelow(True)


def recall_figure(report, budgets, theme, path, metric="coverage", unit="alerts", per="per day"):
    figure, axes = plt.subplots(1, len(budgets), figsize=(4.6 * len(budgets), 3.6), sharey=True)
    figure.patch.set_facecolor(theme["surface"])
    for axis, budget in zip(axes, budgets):
        rows = rows_for(report, metric, "test", budget)
        labels = [DETECTORS[name] for name, _ in rows] + ["Random reviewer (expected)"]
        total = rows[0][1]["reference_keys"]
        values = [row["recovered"] / total for _, row in rows]
        random = rows[0][1]["random_expected_recovered"] / total
        positions = list(range(len(labels)))[::-1]
        colors = [theme["series"][0]] * len(rows) + [theme["neutral"]]
        axis.barh(positions, values + [random], height=0.62, color=colors, edgecolor=theme["surface"],
                  linewidth=2)
        for y, (_, row) in zip(positions, rows):
            axis.text(row["recovered"] / total + 0.015, y, f"{row['recovered']}/{total}", va="center",
                      fontsize=9, color=theme["text"])
        axis.text(random + 0.015, positions[-1], f"{expected(rows[0][1]['random_expected_recovered'])}/{total}",
                  va="center", fontsize=9, color=theme["text"])
        axis.set_yticks(positions, labels, color=theme["text"])
        axis.set_xlim(0, 1.18)
        axis.set_xticks([0, 0.25, 0.5, 0.75, 1], ["0%", "25%", "50%", "75%", "100%"])
        axis.set_title(f"{budget} {unit} reviewed {per}", color=theme["text"], fontsize=10.5, loc="left")
        style(axis, theme)
    figure.text(0.01, 0.01, "Share of red-team authentication keys recovered in the test period "
                "(out-of-sample, chronological split)", color=theme["muted"], fontsize=8.5)
    figure.tight_layout(rect=(0, 0.04, 1, 1))
    figure.savefig(path, facecolor=theme["surface"])
    plt.close(figure)


def gru_figure(report, theme, path):
    metrics = report.get("process_metrics") or {}
    phases = [phase for phase in ("fit", "validation", "test") if phase in metrics]
    figure, axis = plt.subplots(figsize=(6.4, 3.4))
    figure.patch.set_facecolor(theme["surface"])
    height = 0.36
    for offset, (key, label, color) in enumerate((
        ("nll", "GRU (from scratch)", theme["series"][0]),
        ("frequency_baseline_nll", "Smoothed frequency baseline", theme["series"][1]),
    )):
        values = [metrics[phase][key] for phase in phases]
        positions = [index * 1.0 - offset * (height + 0.04) for index in range(len(phases))]
        axis.barh(positions, values, height=height, color=color, label=label, edgecolor=theme["surface"],
                  linewidth=2)
        for y, value in zip(positions, values):
            axis.text(value + 0.03, y, f"{value:.2f}", va="center", fontsize=9, color=theme["text"])
    axis.set_yticks([index - (height + 0.04) / 2 for index in range(len(phases))], phases, color=theme["text"])
    axis.invert_yaxis()
    axis.set_xlabel("Negative log-likelihood of the next process start (nats, lower is better)",
                    color=theme["muted"], fontsize=9)
    axis.set_xlim(0, max(metrics[phase]["frequency_baseline_nll"] for phase in phases) * 1.15)
    legend = axis.legend(frameon=False, fontsize=9, loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2)
    for text in legend.get_texts():
        text.set_color(theme["text"])
    style(axis, theme)
    figure.tight_layout()
    figure.savefig(path, facecolor=theme["surface"])
    plt.close(figure)


def markdown(report, budgets):
    lines = ["| Detector | " + " | ".join(f"Keys @ {b}/day" for b in budgets) + " | Median delay (episodes) |",
             "| --- | " + " | ".join("---:" for _ in budgets) + " | ---: |"]
    episodes = {row["detector"]: row for row in report["episode_coverage"]
                if row["phase"] == "test" and row["budget"] == budgets[0]}
    for name in DETECTORS:
        cells = []
        for budget in budgets:
            row = dict(rows_for(report, "coverage", "test", budget)).get(name)
            cells.append("—" if row is None else f"{row['recovered']} / {row['reference_keys']}")
        delay = episodes.get(name, {}).get("median_detection_delay_seconds")
        delay_text = "—" if delay is None else f"{delay / 60:.0f} min"
        lines.append(f"| {DETECTORS[name]} | " + " | ".join(cells) + f" | {delay_text} |")
    random = [rows_for(report, "coverage", "test", budget)[0][1]["random_expected_recovered"] for budget in budgets]
    lines.append("| Random reviewer (expected) | " + " | ".join(expected(value) for value in random) + " | — |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", type=Path, default=Path("docs/assets"))
    parser.add_argument("--prefix", default="demo")
    parser.add_argument("--budgets", default="10,50")
    parser.add_argument("--per", default="per day", help='Budget period label, e.g. "in the test period"')
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    budgets = [int(value) for value in args.budgets.split(",")]
    args.out.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans", "svg.fonttype": "path", "svg.hashsalt": "eventlens"})
    for mode, theme in THEMES.items():
        recall_figure(report, budgets, theme, args.out / f"{args.prefix}-recall-{mode}.svg", per=args.per)
        recall_figure(report, budgets, theme, args.out / f"{args.prefix}-episodes-{mode}.svg",
                      metric="episode_coverage", unit="episodes", per=args.per)
        if report.get("process_metrics"):
            gru_figure(report, theme, args.out / f"{args.prefix}-gru-{mode}.svg")
    print(markdown(report, budgets))


if __name__ == "__main__":
    main()
