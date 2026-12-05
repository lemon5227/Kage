"""Two-round continual-learning figure from analysis.json (run analyze.py first).

  python3 evidence/reports/r4/fig_rounds.py      # writes fig6_two_rounds.{pdf,png} next to this file

Bars are pass rates (mean of the two seeds; base = one same-session run); dots are the individual seeds.
"""
from pathlib import Path
import json

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

HERE = Path(__file__).resolve().parent
a = json.loads((HERE / 'analysis.json').read_text())['counts']
rate = lambda s: (lambda x, y: x / y)(*map(int, s.split('/')))
GROUPS = (('learned', 'Round-1 families\n(learned)'), ('held_out', 'Round-1 families\n(held out)'),
          ('code', 'Round-2 families\n(new)'))
ARMS = (('Base student', ['A0'], '#9ca3af'), ('After round 1 (R3fg)', ['r3fg0', 'r3fg1'], '#257de0'),
        ('After round 2 (R4)', ['r4s0', 'r4s1'], '#f47230'))

plt.rcParams.update({'font.family': 'serif', 'font.serif': ['DejaVu Serif'], 'font.size': 8.5, 'axes.spines.top': False,
                     'axes.spines.right': False})
fig, ax = plt.subplots(figsize=(5.2, 2.6))
w = 0.26
for i, (label, seeds, color) in enumerate(ARMS):
    for g, (key, _) in enumerate(GROUPS):
        ys = [rate(a[s][key]) for s in seeds]
        x = g + (i - 1) * w
        m = sum(ys) / len(ys)
        ax.bar(x, m, w - 0.03, color=color, label=label if g == 0 else None, zorder=2)
        if len(ys) > 1:
            ax.scatter([x] * len(ys), ys, s=9, color='#1f2937', zorder=3, linewidths=0)
        ax.text(x, max(ys) + 0.025, f'{m:.0%}', ha='center', va='bottom', fontsize=6.5, color='#1f2937')
ax.set_xticks(range(len(GROUPS)), [t for _, t in GROUPS])
ax.set_ylim(0, 1.08)
ax.set_ylabel('Pass rate')
ax.yaxis.grid(True, color='#e5e7eb', lw=0.6, zorder=0)
ax.legend(frameon=False, fontsize=7, loc='upper center', bbox_to_anchor=(0.5, 1.2), ncol=3)
fig.tight_layout()
for ext in ('pdf', 'png'):
    fig.savefig(HERE / f'fig6_two_rounds.{ext}', dpi=200)
