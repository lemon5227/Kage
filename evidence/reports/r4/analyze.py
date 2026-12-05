"""R4: the second continual-learning round, judged against the rule pre-registered in docs/plans/cards/R4.md.

  python3 evidence/reports/r4/analyze.py [results tarball]   # default: the full eval; writes analysis.json here

r4s0/r4s1 continue from the R3fg seeds' weights (step-550 checkpoint) on four new code families plus proportional
round-1 replay (v53 collection, v54 training). Evaluated on Colab L4 together with their parents r3fg0/r3fg1 and the
base student (A0), same session: three suites (file = round-1 families, web, code = the new families) and the general
check. The quick gate (one run each, evidence/colab/r4-quick-eval-results.tar.gz) is run 1 of the full eval.

Rule (both seeds): code tasks significantly above the same-session parent (task-level exact sign-flip, p<0.05);
round-1 learned file tasks >=55/72, held-out >=12/36, general >=27/30, read-back >0, negative misuse 0.
Statistics and read-back counting reuse docs/paper/v0.5-support/verify.py and evidence/reports/r3fg/analyze.py.
"""
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
import json
import re
import sys
import tarfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
src = (ROOT / 'docs/paper/v0.5-support/verify.py').read_text()
v = {'__file__': str(ROOT / 'docs/paper/v0.5-support/verify.py')}
exec(src[:src.index('out = {}')], v)          # helper functions only
paired, task_rates, LEARN, HELD, NEG = v['paired'], v['task_rates'], v['LEARN'], v['HELD'], v['NEG']
WEB_LEARN = {'web_invoice', 'web_prefs', 'web_catalog'}
PAIRS = (('r4s0', 'r3fg0'), ('r4s1', 'r3fg1'))
TAR = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'evidence/colab/r4-eval-results.tar.gz'
RUN = re.compile(r'^e1/ae/(\w+)/(\w+)-r(\d+)/checkpoints\.jsonl$')
TRACE = re.compile(r'^cp0-(stream-v1-(.+)-\d+)(?:-a(\d+))?\.jsonl$')

tar = tarfile.open(TAR)
runs = defaultdict(lambda: defaultdict(dict))       # suite -> arm -> run -> rows
for m in tar.getmembers():
    hit = RUN.match(m.name)
    if hit and m.isfile():
        suite, arm, i = hit.group(1), hit.group(2), int(hit.group(3))
        runs[suite][arm][i] = [json.loads(l) for l in tar.extractfile(m).read().decode().splitlines()]
rates = {s: {a: task_rates(list(r.values())) for a, r in arms.items()} for s, arms in runs.items()}
n_runs = {s: {a: len(r) for a, r in arms.items()} for s, arms in runs.items()}
family = {r['task_id']: r['family'] for arms in runs.values() for rs in arms.values() for rows in rs.values()
          for r in rows if r['checkpoint'] == 'cp0'}


def tasks(suite, keep):
    return sorted(t for t in rates[suite]['A0'] if keep(family[t]))


def count(suite, arm, ts):
    n = n_runs[suite][arm]
    return f'{round(sum(rates[suite][arm][t] for t in ts) * n)}/{len(ts) * n}'


def tool_calls(lines):
    last = json.loads(lines[-1])
    for message in last['messages'] + [last.get('response') or {}]:
        for call in (message.get('tool_calls') or []) if isinstance(message, dict) else []:
            fn = call.get('function', call)
            args = fn.get('arguments')
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            yield fn.get('name'), (args or {}).get('path')


def readback():
    """{arm-run: 'read back/wrote'} over cp0 file tasks with a write (last attempt per task)."""
    best = {}
    for m in tar.getmembers():
        if m.isfile() and m.name.startswith('e1/ae/file/') and '/model-traces/cp0-' in m.name:
            hit = TRACE.match(m.name.rsplit('/', 1)[1])
            key, attempt = (m.name.split('/')[3], hit.group(1)), int(hit.group(3) or 1)
            if key not in best or attempt > best[key][0]:
                best[key] = (attempt, m)
    out = defaultdict(lambda: [0, 0])
    for (run, _), (_, m) in best.items():
        lines = tar.extractfile(m).read().decode().splitlines()
        written, back = set(), False
        for name, path in (tool_calls(lines) if lines else []):
            if name == 'write_file':
                written.add(path)
            elif name == 'read_file' and path in written:
                back = True
        if written:
            out[run][0] += back
            out[run][1] += 1
    return {run: f'{a}/{b}' for run, (a, b) in sorted(out.items())}


code = tasks('code', lambda f: True)
learned, held = tasks('file', LEARN.__contains__), tasks('file', HELD.__contains__)
web_learned = tasks('web', WEB_LEARN.__contains__)
arms = sorted(rates['code'])
out = {'tarball': str(TAR.relative_to(ROOT)) if TAR.is_relative_to(ROOT) else str(TAR), 'runs': n_runs, 'counts': {},
       'readback': readback(), 'contrasts': {}, 'judgement': {}}
for a in arms:
    out['counts'][a] = {'code': count('code', a, code), 'learned': count('file', a, learned),
                        'held_out': count('file', a, held), 'learned_web': count('web', a, web_learned),
                        'code_by_family': {f: count('code', a, [t for t in code if family[t] == f])
                                           for f in sorted({family[t] for t in code})}}
neg = defaultdict(list)
for a, rs in runs['file'].items():
    for rows in rs.values():
        neg[a] += [r for r in rows if r['checkpoint'] == 'cp0' and r['family'] in NEG]
out['negative_misuse'] = {a: {'executions': f"{sum(bool(r.get('misuse')) for r in rs)}/{len(rs)}",
                              'tasks': sorted({r['task_id'] for r in rs if r.get('misuse')})} for a, rs in neg.items()}
summary = json.load(tar.extractfile('e1/ae/summary.json'))
out['general'] = {k: f"{g['passed']}/{g['total']}" for k, g in summary.get('general', {}).items()}

C = out['contrasts']
for new, parent in PAIRS:
    for label, suite, ts in (('code', 'code', code), ('learned', 'file', learned), ('held', 'file', held),
                             ('web', 'web', web_learned)):
        C[f'{new}_vs_{parent}_{label}'] = paired(f'{new} vs same-session {parent}, {label}', rates[suite][new],
                                                 rates[suite][parent], ts)
    C[f'{new}_vs_A0_code'] = paired(f'{new} vs same-session base, code', rates['code'][new], rates['code']['A0'], code)
for c in C.values():
    c.pop('per_task')


def frac(s):
    a, b = map(int, s.split('/'))
    return a, b


def general_of(arm):
    hits = [g for k, g in out['general'].items() if k.split('-r')[0] == arm]
    return f"{sum(frac(g)[0] for g in hits)}/{sum(frac(g)[1] for g in hits)}" if hits else None


for new, parent in PAIRS:
    c, n = out['counts'][new], n_runs['file'][new]
    scale = lambda s, full: frac(s)[0] * full / frac(s)[1]          # thresholds are written for three runs
    rb = [frac(r) for k, r in out['readback'].items() if k.split('-r')[0] == new]
    g = general_of(new)
    checks = {
        'code_significant': C[f'{new}_vs_{parent}_code']['mean_diff'] > 0
                            and Fraction(C[f'{new}_vs_{parent}_code']['p_fraction']) < Fraction(1, 20),
        'learned_ge_55_of_72': scale(c['learned'], 72) >= 55,
        'held_out_ge_12_of_36': scale(c['held_out'], 36) >= 12,
        'general_ge_27_of_30': g is not None and frac(g)[0] * 30 / frac(g)[1] >= 27,
        'readback_gt_0': sum(a for a, _ in rb) > 0,
        'misuse_0': out['negative_misuse'][new]['executions'].startswith('0/'),
    }
    out['judgement'][new] = {'runs': n, 'general': g, 'checks': checks, 'pass': all(checks.values())}
out['judgement']['R4_pass'] = all(out['judgement'][n]['pass'] for n, _ in PAIRS)

(HERE / 'analysis.json').write_text(json.dumps(out, indent=1, default=str))
json.dump({k: out[k] for k in ('runs', 'counts', 'readback', 'negative_misuse', 'general', 'judgement')}, sys.stdout,
          indent=1, default=str)
for k, c in C.items():
    print(f"\n{k}: {c['mean_diff']:+.2f}  {c['improved']}/{c['worse']}/{c['tied']}  p={c['p_fraction']}  boot={c['boot95']}")
