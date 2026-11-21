"""Lightweight translation review ledger & maintenance-phase T2/T3 workflow
(2026-11-01; updated 2026-11-21 for compact snapshot, M attestation, diff-selected T2, and T3 sampling).

Subcommands:
  status                      progress against the current translation files (A/B vs M separated)
  next [--max N] [--path P]   print the next unreviewed slice (release-required units, file order)
  prepare BATCH [--max N] [--path P] [--units FILE] [--from-diff REVSPEC]
                [--expand-runtime-keys | --no-expand-runtime-keys] [--lane {A,B}]
                              freeze .artifacts/.../batches/BATCH/input.json and lane prompts (strictly blind)
  collect BATCH LANE RAW      extract the lane JSON (first JSON object in RAW) into batches/BATCH/LANE.json
  strict BATCH                validate the confirmed edits of batches/BATCH/decision.json with `tools/i18n proposal --strict`
  record BATCH                append reviewed units to ledger.jsonl (decision.json optional only when 0 ISSUE)
  compact                     compact snapshot + ledger to live units in state-snapshot.json, verify exact equivalence
  attest BATCH (--units FILE | --all-pending) [--exclude FILE] --reason STR
                              record maintainer-authorized term/name callbacks in lane M (never counted as A/B)
  sample-t3 TAG --since COMMIT --seed INT [--changed N] [--unchanged M] [--dry-run]
                              draw two-stratum blind quality samples (changed incl. M vs unchanged)

A unit is reviewed for a lane when (unit_id, revision_key) is in state-snapshot.json (or legacy seed-R296.json)
or ledger.jsonl for that lane. Changing a target changes its revision, so the unit returns to the queue.
"""
from __future__ import annotations
import argparse, json, random, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from i18nlib import full_review as fr  # noqa: E402
from i18nlib.config import load_manifest  # noqa: E402
from i18nlib.cli_common import _inject_public_dlc_env  # noqa: E402
from i18nlib.locale_model import LocaleLoader  # noqa: E402
from i18nlib.runtime import LuaRuntime  # noqa: E402

LITE = ROOT / 'evidence/lite-review'
SCRATCH = ROOT / '.artifacts/i18n/lite-review/batches'
QUALITY_SCRATCH = ROOT / '.artifacts/i18n/sample-quality'
QUALITY_EVIDENCE = ROOT / 'evidence/quality'
SNAPSHOT = LITE / 'state-snapshot.json'
SEED = LITE / 'seed-R296.json'
LEDGER = LITE / 'ledger.jsonl'


def _scratch_file(batch, name):
    cand = SCRATCH / batch / name
    return cand if cand.exists() else LITE / 'batches' / batch / name


CORE = '624a67329fe2ad440c5b344785a9c73fcf22ae63'
ENGINE_REPO = Path('/workspace/t-engine4')
DLC = {'tome-cults': Path('/workspace/tome4-dlcs/cults'), 'tome-orcs': Path('/workspace/tome4-dlcs/orcs'),
       'tome-ashes-urhrok': Path('/workspace/tome4-dlcs/ashes-urhrok')}
MAX = 80
FILL = 20   # smallest remainder worth filling from a section that does not fit whole


def units():
    _inject_public_dlc_env()
    rows, _ = fr.current_units(load_manifest())
    return [u for u in rows if u['disposition'] == 'release-required']


def _load_snapshot(path):
    done = {'A': set(), 'B': set(), 'M': set()}
    snap = json.loads(path.read_text())
    for uid, val in snap.get('units', {}).items():
        pairs = [val] if (val and isinstance(val[0], str)) else val
        for rev, lanes_str in pairs:
            for lane in lanes_str:
                done.setdefault(lane, set()).add((uid, rev))
    return done


def _format_snapshot(compacted_commit, snap_units):
    lines = [
        '{',
        ' "schema_version": 2,',
        f' "compacted_at_commit": {json.dumps(compacted_commit)},',
        f' "unit_count": {len(snap_units)},',
        ' "units": {',
    ]
    items = sorted(snap_units.items())
    for i, (uid, val) in enumerate(items):
        comma = ',' if i + 1 < len(items) else ''
        lines.append(f'  {json.dumps(uid)}: {json.dumps(val, separators=(",", ":"))}{comma}')
    lines.append(' }')
    lines.append('}')
    return '\n'.join(lines) + '\n'


def reviewed():
    if SNAPSHOT.exists():
        done = _load_snapshot(SNAPSHOT)
    else:
        done = {'A': set(), 'B': set(), 'M': set()}
        if SEED.exists():
            seed = json.loads(SEED.read_text())
            for r in seed['units']:
                for lane in ('A', 'B'):
                    if r.get(lane):
                        done[lane].add((r['unit_id'], r['revision_key']))
    if LEDGER.exists():
        for line in LEDGER.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            for lane in r['lanes']:
                done.setdefault(lane, set()).add((r['unit_id'], r['revision_key']))
    return done


def order_key(u):
    o = u['occurrence']
    return (o['translation_path'], o['document_ordinal'])


def pending(us, done, lane='A'):
    if lane == 'B':   # B backfill: only units A has already reviewed at this revision
        return sorted((u for u in us if (u['unit_id'], u['revision_key']) in done['A']
                       and (u['unit_id'], u['revision_key']) not in done['B']), key=order_key)
    return sorted((u for u in us if (u['unit_id'], u['revision_key']) not in done['A']
                   and (u['unit_id'], u['revision_key']) not in done['M']), key=order_key)


def select(us, done, max_n, path=None, lane='A'):
    rest = [u for u in pending(us, done, lane) if path is None or u['occurrence']['section'] == path
            or u['occurrence']['section'].startswith(path)]
    if not rest:
        return []
    # group by section in file order; take whole sections while they fit; when the next section does not fit and
    # at least FILL slots remain, fill the batch with its head (the rest of that section starts the next batch)
    groups, seen = [], {}
    for u in rest:
        s = u['occurrence']['section']
        if s not in seen:
            seen[s] = len(groups); groups.append([])
        groups[seen[s]].append(u)
    out = []
    for g in groups:
        if not out and len(g) > max_n:
            return g[:max_n]
        if len(out) + len(g) > max_n:
            if max_n - len(out) >= FILL:
                out += g[:max_n - len(out)]
            break
        out += g
    return out


def _read_id_list(path):
    raw = Path(path).read_text().strip()
    if not raw:
        return set()
    if raw.startswith('['):
        return {str(x).strip() for x in json.loads(raw) if str(x).strip()}
    return {line.strip() for line in raw.splitlines() if line.strip() and not line.strip().startswith('#')}


def _git_output(*args):
    r = subprocess.run(['git', *args], cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f'git {" ".join(args)} failed: {r.stderr.strip()}')
    return r.stdout


def diff_units(us, revspec):
    """Return current live units whose translation (target/args_order/special) changed vs revspec.
    Used strictly for selection; old targets are never persisted or exposed to reviewers."""
    base_ref = revspec.split('..', 1)[0] if '..' in revspec else revspec
    if not base_ref:
        raise SystemExit(f'invalid revspec: {revspec}')
    diff_out = _git_output('diff', '--name-only', revspec, '--', '*.lua')
    changed_files = {line.strip() for line in diff_out.splitlines() if line.strip()}
    by_file = {}
    for u in us:
        by_file.setdefault(u['occurrence']['translation_path'], []).append(u)
    manifest = load_manifest()
    loader = LocaleLoader(LuaRuntime(manifest))
    changed = []
    for relpath in sorted(changed_files & set(by_file)):
        r = subprocess.run(['git', 'show', f'{base_ref}:{relpath}'], cwd=ROOT, capture_output=True)
        if r.returncode != 0:
            changed.extend(by_file[relpath])
            continue
        old_doc = loader.load_bytes(r.stdout, logical_path=relpath)
        old_buckets = {}
        for rec in old_doc.translations:
            k = (rec['section'], rec['source'], rec['source_tag'])
            old_buckets.setdefault(k, []).append((rec['target'], rec['args_order'], rec.get('special')))
        cur_counts = {}
        for u in sorted(by_file[relpath], key=order_key):
            o = u['occurrence']
            k = (o['section'], o['source'], o['source_tag'])
            idx = cur_counts.get(k, 0)
            cur_counts[k] = idx + 1
            old_list = old_buckets.get(k, [])
            cur_val = (o['target'], o['args_order'], o.get('special'))
            if idx >= len(old_list) or old_list[idx] != cur_val:
                changed.append(u)
    return sorted(changed, key=order_key)


def expand_runtime_keys(us, chosen):
    """Expand chosen units to include all release-required units sharing the same (source, source_tag) runtime key."""
    keys = {(u['occurrence']['source'], u['occurrence']['source_tag']) for u in chosen}
    return sorted((u for u in us if (u['occurrence']['source'], u['occurrence']['source_tag']) in keys), key=order_key)


_src_cache = {}


def source_text(section):
    head, _, rest = section.partition('/')
    if head == 'mod-tome':
        key = ('core', 'game/modules/tome/' + rest)
    elif head == 'engine':
        key = ('core', 'game/engines/default/engine/' + rest)
    elif head in DLC:
        key = ('dlc', str(DLC[head] / head / rest))
    else:
        return None, None
    if key not in _src_cache:
        if key[0] == 'core':
            r = subprocess.run(['git', '-C', str(ENGINE_REPO), 'show', f'{CORE}:{key[1]}'], capture_output=True)
            _src_cache[key] = r.stdout.decode('utf-8', 'replace') if r.returncode == 0 else None
        else:
            p = Path(key[1])
            _src_cache[key] = p.read_text('utf-8', 'replace') if p.exists() else None
    loc = (f'{key[1]} @ {CORE[:12]} (pinned core)' if key[0] == 'core'
           else f'{key[1]} (unpinned public DLC checkout)')
    return _src_cache[key], loc


def locate(text, source):
    if text is None:
        return []
    lines = text.splitlines()
    first = source.split('\n')[0]
    needles = [json.dumps(first, ensure_ascii=False)[1:-1], first]
    hits = []
    for n in needles:
        if not n.strip():
            continue
        hits = [i + 1 for i, l in enumerate(lines) if n in l]
        if hits:
            break
    return hits[:5]


def grep_core(source):
    """Hints for sections with no single source file (.always_merge etc.): quoted literal hits at the pinned core."""
    first = source.split('\n')[0]
    if len(first.strip()) < 3:
        return []
    r = subprocess.run(['git', '-C', str(ENGINE_REPO), 'grep', '-n', '-F', '-e', f'"{first}"', '-e', f"'{first}'",
                        CORE, '--', 'game/', ':(exclude,glob)**/locales/**'], capture_output=True)
    hits = []
    for line in r.stdout.decode('utf-8', 'replace').splitlines()[:5]:
        _, path, number, _ = line.split(':', 3)     # <commit>:<path>:<line>:<text>
        hits.append(f'{path}:{number}')
    return hits


def entry(u):
    o = u['occurrence']
    text, loc = source_text(o['section'])
    if loc is None:
        hits = grep_core(o['source'])
        return {'id': u['unit_id'][:12], 'unit_id': u['unit_id'], 'revision_key': u['revision_key'],
                'translation_file': o['translation_path'], 'translation_line': u['line'],
                'section': o['section'], 'source_tag': o['source_tag'], 'args_order': o['args_order'],
                'source': o['source'], 'target': o['target'],
                'source_file': f'git grep @ {CORE[:12]} (pinned core; no single source file)' if hits else None,
                'source_lines': hits}
    return {'id': u['unit_id'][:12], 'unit_id': u['unit_id'], 'revision_key': u['revision_key'],
            'translation_file': o['translation_path'], 'translation_line': u['line'],
            'section': o['section'], 'source_tag': o['source_tag'], 'args_order': o['args_order'],
            'source': o['source'], 'target': o['target'], 'source_file': loc,
            'source_lines': locate(text, o['source'])}


PROMPT = """轻量审核 {lane}（{batch}）。逐条审 {path} 中的译文，有源码或语境证据的问题报 ISSUE，否则 OK。
读完 docs/lite-review-reviewer.md 的规则后开始。核心源码只用固定提交（git -C /workspace/t-engine4 show {core}:<path>），DLC 读 /workspace/tome4-dlcs 下公开检出。
只读本批输入、源码、terminology/ 和上述规则；不要读其他批次文件、账本、handoff、维护记录或 git 历史（盲审）。仓库只读；把结果 JSON 写到 {out}。最终回复只写一行摘要，不要贴 JSON：`{batch} {lane}: N verdicts, ISSUE k: [id, ...]`。"""


def prepare(batch, max_n, path, units_file, lane=None, from_diff=None, expand_keys=None):
    us = units()
    done = reviewed()
    if units_file and from_diff:
        raise SystemExit('cannot combine --units and --from-diff')
    if units_file:
        want = _read_id_list(units_file)
        chosen = sorted((u for u in us if u['unit_id'] in want or u['unit_id'][:12] in want), key=order_key)
    elif from_diff:
        chosen = diff_units(us, from_diff)
        if path:
            chosen = [u for u in chosen if u['occurrence']['section'] == path
                      or u['occurrence']['section'].startswith(path)]
    else:
        chosen = select(us, done, max_n, path, lane or 'A')
    do_expand = (bool(units_file or from_diff) if expand_keys is None else bool(expand_keys))
    if do_expand and chosen:
        chosen = expand_runtime_keys(us, chosen)
    if not chosen:
        raise SystemExit('nothing pending')
    d = SCRATCH / batch
    if (d / 'input.json').exists() or (LITE / 'batches' / batch / 'decision.json').exists():
        raise SystemExit('batch exists: ' + batch)
    d.mkdir(parents=True, exist_ok=True)
    # Blind review: input contains ONLY current entry() fields (no old target, diff, or change reason).
    entries = [entry(u) for u in chosen]
    lanes = [lane] if lane else ['A', 'B']
    data = {'batch': batch, 'core_commit': CORE, 'count': len(entries), 'lanes': lanes,
            'sections': sorted({e['section'] for e in entries}), 'entries': entries}
    (d / 'input.json').write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n')
    for ln in lanes:
        out = f'/tmp/lite-review/{batch}-{ln}.json'
        rel_in = str(d / 'input.json').replace(str(ROOT) + '/', '')
        (d / f'prompt-{ln}.txt').write_text(PROMPT.format(lane=ln, batch=batch, path=rel_in, core=CORE, out=out))
    Path('/tmp/lite-review').mkdir(exist_ok=True)
    print(json.dumps({'batch': batch, 'count': len(entries), 'lanes': lanes,
                      'expanded_runtime_keys': do_expand, 'sections': data['sections']}, ensure_ascii=False))


def first_json(raw):
    i = raw.find('{')
    while i >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(raw[i:])
            if isinstance(obj, dict) and 'verdicts' in obj:
                return obj
        except json.JSONDecodeError:
            pass
        i = raw.find('{', i + 1)
    raise SystemExit('no verdict JSON found')


def collect(batch, lane, raw_path):
    d = SCRATCH / batch
    d.mkdir(parents=True, exist_ok=True)
    inp = json.loads(_scratch_file(batch, 'input.json').read_text())
    raw = Path(raw_path).read_text()
    obj = first_json(raw)
    ids = [e['id'] for e in inp['entries']]
    got = {}
    for v in obj['verdicts']:
        k = str(v.get('id', ''))[:12]
        if k not in ids or v.get('verdict') not in ('OK', 'ISSUE'):
            raise SystemExit(f'bad verdict row: {v}')
        got[k] = v
    missing = [k for k in ids if k not in got]
    if missing:
        raise SystemExit(f'missing {len(missing)} verdicts: {missing[:5]}')
    (d / f'{lane}.raw.txt').write_text(raw)
    (d / f'{lane}.json').write_text(json.dumps({'lane': lane, 'verdicts': [got[k] for k in ids]}, ensure_ascii=False, indent=1) + '\n')
    iss = [k for k in ids if got[k]['verdict'] == 'ISSUE']
    print(f'{lane} {len(ids)} verdicts; ISSUE {len(iss)}: {iss}')
    for k in iss:
        e = next(x for x in inp['entries'] if x['id'] == k)
        print(f'--- {k} [{e["section"]}] {e["source"][:120]!r}\n    T: {e["target"][:120]!r}\n    O: {got[k].get("observation", "")[:600]}')


def record(batch):
    """Record reviewed units of BATCH into ledger.jsonl.
    decision.json is required whenever any lane reported an ISSUE, and may be omitted ONLY when all expected lanes
    exist, cover 100% of input.json entries, and report 0 ISSUE."""
    d = LITE / 'batches' / batch
    inp = json.loads(_scratch_file(batch, 'input.json').read_text())
    expected_lanes = inp.get('lanes', ['A', 'B'])
    entry_ids = {e['id'] for e in inp['entries']}
    lanes = {}
    for lane in expected_lanes:
        lf = _scratch_file(batch, f'{lane}.json')
        if not lf.exists():
            raise SystemExit(f'missing lane file for {batch}: {lane}.json')
        ldata = json.loads(lf.read_text())
        vids = {v['id'] for v in ldata.get('verdicts', [])}
        if vids != entry_ids:
            missing = sorted(entry_ids - vids)[:5]
            extra = sorted(vids - entry_ids)[:5]
            raise SystemExit(f'lane {lane} verdict coverage mismatch (missing={missing}, extra={extra})')
        lanes[lane] = ldata
    issues = {v['id'] for lane in lanes.values() for v in lane['verdicts'] if v['verdict'] == 'ISSUE'}
    dec_path = d / 'decision.json'
    if dec_path.exists():
        dec = json.loads(dec_path.read_text())
        conf = {c['id'] for c in dec.get('confirmed', [])}
        adv = {c['id'] for c in dec.get('advisory', [])}
        rej = {c['id'] if isinstance(c, dict) else c for c in dec.get('rejected', [])}
        if not issues <= conf | adv | rej:
            raise SystemExit(f'unadjudicated ISSUE: {sorted(issues - conf - adv - rej)}')
        if conf and not _scratch_file(batch, 'strict-result.json').exists():
            raise SystemExit('confirmed edits need `lite_review.py strict BATCH` first')
    else:
        if issues:
            raise SystemExit(f'ISSUE present without decision.json: {sorted(issues)}')
        conf = adv = rej = set()
    already = set()
    if LEDGER.exists():
        for line in LEDGER.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r['batch'] == batch:
                already.add(r['unit_id'])
    n = 0
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    with LEDGER.open('a') as fh:
        for e in inp['entries']:
            if e['unit_id'] in already:
                continue
            v = {lane: next(x for x in lanes[lane]['verdicts'] if x['id'] == e['id'])['verdict'] for lane in lanes}
            status_str = ('confirmed' if e['id'] in conf else 'advisory' if e['id'] in adv
                          else 'rejected' if e['id'] in rej else 'ok')
            fh.write(json.dumps({'batch': batch, 'unit_id': e['unit_id'], 'revision_key': e['revision_key'],
                                 'section': e['section'], 'lanes': sorted(lanes), 'verdicts': v, 'host': status_str},
                                ensure_ascii=False, sort_keys=True) + '\n')
            n += 1
    print(f'recorded {n} units ({len(conf)} confirmed, {len(adv)} advisory, {len(rej)} rejected)')


def strict(batch):
    """Strict proposal validation of the confirmed edits, in the validator shape used by the W63 repairs."""
    from i18nlib import full_review as f
    from i18nlib.workset import create_workset, proposal_template_for
    from i18nlib.lint import stable_entry_id
    d = LITE / 'batches' / batch
    s = SCRATCH / batch
    s.mkdir(parents=True, exist_ok=True)
    inp = {e['id']: e for e in json.loads(_scratch_file(batch, 'input.json').read_text())['entries']}
    dec = json.loads((d / 'decision.json').read_text())
    m = load_manifest()
    comp = {c.translation: c.id for c in m.components}
    live = {u['unit_id']: u for u in units()}
    groups = {}
    for c in dec.get('confirmed', []):
        e = inp[c['id']]
        o = live[e['unit_id']]['occurrence']
        if o['target'] == e['target']:
            raise SystemExit(f'{c["id"]}: target not edited yet')
        groups.setdefault(comp[e['translation_file']], []).append((c, e, o))
    results = []
    for component, rows in groups.items():
        items, targets = [], {}
        for c, e, o in rows:
            eid = stable_entry_id(component, e['section'], e['source'], e['source_tag'])
            targets[eid] = o['target']
            items.append({'entry_id': eid, 'component': component, 'section': e['section'], 'source': e['source'],
                          'source_tag': e['source_tag'], 'previous_target': e['target'],
                          'previous_args_order': e['args_order'], 'previous_special': o.get('special'),
                          'host_repair_unit_id': e['unit_id']})
        out = ROOT / '.artifacts/i18n/lite-review' / batch / component
        out.mkdir(parents=True, exist_ok=True)
        report = {'schema_version': 1, 'component': component, 'untranslated': items,
                  'derivation_kind': 'host-confirmed-target-repair-selection in merge-report-compatible validator shape',
                  'meaning': 'untranslated is the required validator container name only: these items already have '
                             'translations. Lite review batch ' + batch + ' confirmed edits.',
                  'provenance': [{'host_record': str((d / 'decision.json').relative_to(ROOT))}]}
        report['merge_id'] = f.sha(f.canonical(report))
        rp = out / 'confirmed-repair-selection.json'
        rp.write_bytes(f.canonical(report))
        w = create_workset(m, merge_report_path=rp, limit=len(items), section_prefix=None, classification='all')
        proposal = proposal_template_for(w)
        for p in proposal['proposals']:
            p['target'] = targets[p['entry_id']]
            p['notes'] = f'Lite review batch {batch} host-confirmed edit'
        pp = out / 'proposal.json'
        pp.write_bytes(f.canonical(proposal))
        r = subprocess.run(['python3', '-B', 'tools/i18n', 'proposal', '--workset', str(w['output']), '--proposal', str(pp),
                            '--strict', '--json'], capture_output=True, text=True, cwd=ROOT)
        results.append({'component': component, 'units': [e['unit_id'] for _, e, _ in rows], 'exit_code': r.returncode,
                        'stdout': r.stdout[-4000:], 'stderr': r.stderr[-4000:]})
        if r.returncode:
            print(r.stdout[-3000:], r.stderr[-3000:])
            raise SystemExit(f'strict proposal failed for {component}')
    (s / 'strict-result.json').write_text(json.dumps(results, ensure_ascii=False, indent=1) + '\n')
    print('strict ok:', {g: len(v) for g, v in groups.items()})


def compact():
    """Compact snapshot/seed + ledger into state-snapshot.json intersected with live units,
    truncate ledger.jsonl, and verify exact per-lane equivalence."""
    us = units()
    before = reviewed()
    live_before = {
        lane: {(u['unit_id'], u['revision_key']) for u in us if (u['unit_id'], u['revision_key']) in before[lane]}
        for lane in ('A', 'B', 'M')
    }
    pend_a_before = [u['unit_id'] for u in pending(us, before, 'A')]
    pend_b_before = [u['unit_id'] for u in pending(us, before, 'B')]

    snap_units = {}
    for u in us:
        key = (u['unit_id'], u['revision_key'])
        lanes_str = ''.join(lane for lane in ('A', 'B', 'M') if key in before[lane])
        if lanes_str:
            snap_units[u['unit_id']] = [u['revision_key'], lanes_str]

    r = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, capture_output=True, text=True)
    head = r.stdout.strip() if r.returncode == 0 else None
    text = _format_snapshot(head, snap_units)
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(text)
    LEDGER.write_text('')

    after = reviewed()
    live_after = {
        lane: {(u['unit_id'], u['revision_key']) for u in us if (u['unit_id'], u['revision_key']) in after[lane]}
        for lane in ('A', 'B', 'M')
    }
    pend_a_after = [u['unit_id'] for u in pending(us, after, 'A')]
    pend_b_after = [u['unit_id'] for u in pending(us, after, 'B')]
    if live_after != live_before or pend_a_after != pend_a_before or pend_b_after != pend_b_before:
        raise RuntimeError('compact equivalence verification failed!')

    print(json.dumps({
        'snapshot': str(SNAPSHOT.relative_to(ROOT)) if SNAPSHOT.is_relative_to(ROOT) else str(SNAPSHOT),
        'live_units': len(us),
        'snapshot_units': len(snap_units),
        'reviewed_A': len(live_after['A']),
        'reviewed_B': len(live_after['B']),
        'attested_M': len(live_after['M']),
        'pending_A': len(pend_a_after),
        'pending_B_backfill': len(pend_b_after),
        'equivalence_verified': True,
    }, ensure_ascii=False, indent=1))


def attest(batch, units_file=None, all_pending=False, exclude_file=None, reason=''):
    """Record maintainer-authorized term/name callbacks into lane M (separate from A/B)."""
    if not re.fullmatch(r'(\d{4}|M-[0-9A-Za-z._-]+)', batch):
        raise SystemExit('batch must be 4 digits or M-<tag>')
    if not reason.strip():
        raise SystemExit('--reason is required')
    if bool(units_file) == bool(all_pending):
        raise SystemExit('specify exactly one of --units FILE or --all-pending')
    us = units()
    done = reviewed()
    if all_pending:
        chosen = pending(us, done, 'A')
    else:
        want = _read_id_list(units_file)
        chosen = sorted((u for u in us if u['unit_id'] in want or u['unit_id'][:12] in want), key=order_key)
    if exclude_file:
        excl = _read_id_list(exclude_file)
        chosen = [u for u in chosen if u['unit_id'] not in excl and u['unit_id'][:12] not in excl]
    if not chosen:
        raise SystemExit('no units matched for M attestation')
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with LEDGER.open('a') as fh:
        for u in chosen:
            key = (u['unit_id'], u['revision_key'])
            if key in done['M']:
                continue
            fh.write(json.dumps({
                'batch': batch,
                'unit_id': u['unit_id'],
                'revision_key': u['revision_key'],
                'section': u['occurrence']['section'],
                'lanes': ['M'],
                'host': 'attested_M',
                'reason': reason.strip(),
            }, ensure_ascii=False, sort_keys=True) + '\n')
            n += 1
    print(json.dumps({'batch': batch, 'attested_M_added': n, 'matched': len(chosen)}, ensure_ascii=False))


T3_PROMPT = """T3 抽样质量复核（{tag} / {stratum}）。逐条盲审 {path} 中的译文，有源码或语境证据的问题报 ISSUE，否则 OK。
读完 docs/lite-review-reviewer.md 的规则后开始。核心源码只用固定提交（git -C /workspace/t-engine4 show {core}:<path>），DLC 读 /workspace/tome4-dlcs 下公开检出。
只读本批输入、源码、terminology/ 统一术语表和上述规则；不要读账本、handoff、维护记录或 git 历史（盲审）。仓库只读；把结果 JSON 写到 {out}。最终回复只写一行摘要：`T3 {tag} {stratum}: N verdicts, ISSUE k: [id, ...]`。"""


def sample_t3(tag, since, seed, changed_n=30, unchanged_n=30, dry_run=False):
    """Draw deterministic two-stratum blind quality samples:
    Stratum 1 (changed): deduplicated changed units since COMMIT, ensuring M-attested units are included in pool & sampled.
    Stratum 2 (unchanged): untouched live units outside Stratum 1.
    Outputs blind reviewer inputs to .artifacts/i18n/sample-quality/<tag>/ (NO per-entry preferred hints)
    and a concise Markdown report template to evidence/quality/sample-<tag>.md (or .artifacts/ if --dry-run)."""
    if not re.fullmatch(r'[0-9A-Za-z._-]+', tag):
        raise SystemExit('invalid tag (allowed: [0-9A-Za-z._-]+)')
    us = units()
    done = reviewed()
    changed_by_diff = diff_units(us, since)
    m_set = {(u['unit_id'], u['revision_key']) for u in us if (u['unit_id'], u['revision_key']) in done['M']}
    changed_map = {u['unit_id']: u for u in changed_by_diff}
    for u in us:
        if (u['unit_id'], u['revision_key']) in m_set:
            changed_map.setdefault(u['unit_id'], u)
    changed_pool = sorted(changed_map.values(), key=order_key)
    changed_ids = set(changed_map)
    unchanged_pool = sorted((u for u in us if u['unit_id'] not in changed_ids), key=order_key)

    rng1 = random.Random(seed)
    if len(changed_pool) <= changed_n:
        sample_changed = list(changed_pool)
    else:
        m_in_pool = [u for u in changed_pool if (u['unit_id'], u['revision_key']) in m_set]
        other_in_pool = [u for u in changed_pool if (u['unit_id'], u['revision_key']) not in m_set]
        if m_in_pool:
            m_quota = min(len(m_in_pool), max(1, round(changed_n * len(m_in_pool) / len(changed_pool))))
            other_quota = min(len(other_in_pool), changed_n - m_quota)
            if m_quota + other_quota < changed_n:
                m_quota = min(len(m_in_pool), changed_n - other_quota)
            sample_changed = sorted(rng1.sample(m_in_pool, m_quota) + rng1.sample(other_in_pool, other_quota), key=order_key)
        else:
            sample_changed = sorted(rng1.sample(changed_pool, changed_n), key=order_key)

    rng2 = random.Random(seed + 1)
    sample_unchanged = (list(unchanged_pool) if len(unchanged_pool) <= unchanged_n
                        else sorted(rng2.sample(unchanged_pool, unchanged_n), key=order_key))

    head = _git_output('rev-parse', 'HEAD').strip()
    out_dir = QUALITY_SCRATCH / tag
    out_dir.mkdir(parents=True, exist_ok=True)
    for stratum, picked in (('changed', sample_changed), ('unchanged', sample_unchanged)):
        # Strictly blind: entry(u) only, NO per-entry preferred hints, NO M-lane metadata.
        entries = [entry(u) for u in picked]
        in_path = out_dir / f'input-{stratum}.json'
        in_path.write_text(json.dumps({
            'tag': tag, 'stratum': stratum, 'core_commit': CORE, 'count': len(entries),
            'sections': sorted({e['section'] for e in entries}), 'entries': entries,
        }, ensure_ascii=False, indent=1) + '\n')
        rel_in = str(in_path).replace(str(ROOT) + '/', '')
        (out_dir / f'prompt-{stratum}.txt').write_text(T3_PROMPT.format(
            tag=tag, stratum=stratum, path=rel_in, core=CORE, out=f'/tmp/t3-{tag}-{stratum}.json'))

    m_sampled = [u['unit_id'] for u in sample_changed if (u['unit_id'], u['revision_key']) in m_set]
    meta = {
        'tag': tag,
        'head_commit': head,
        'since': since,
        'seed': seed,
        'total_live_units': len(us),
        'changed_population': len(changed_pool),
        'changed_population_M': sum((u['unit_id'], u['revision_key']) in m_set for u in changed_pool),
        'changed_sampled': len(sample_changed),
        'changed_sampled_M': len(m_sampled),
        'unchanged_population': len(unchanged_pool),
        'unchanged_sampled': len(sample_unchanged),
        'm_unit_ids_sampled': m_sampled,
    }
    (out_dir / 'meta.json').write_text(json.dumps(meta, ensure_ascii=False, indent=1) + '\n')

    report_md = f"""# T3 抽样质量复核报告（{tag}）

- **复核提交**：`{head}`
- **变更基线 (`--since`)**：`{since}`
- **随机种子 (`--seed`)**：`{seed}`
- **全库 release-required 母体**：`{len(us)}`
- **分层抽样**：
  - **Stratum 1（本期变更，含 M 认证条目）**：母体 `{len(changed_pool)}`（其中 `M` 条目 `{meta['changed_population_M']}`） → 抽样 `{len(sample_changed)}`（含 `M` 条目 `{len(m_sampled)}`）
  - **Stratum 2（全库未改存量）**：母体 `{len(unchanged_pool)}` → 抽样 `{len(sample_unchanged)}`
- **盲审规则**：审核员仅读取统一 `terminology/`、源码与规则文档，输入包不附逐条 `preferred` 提示，不暴露旧译或 `M` 标记。

## 1. 分层复核结果（待填入）

| 分层 | 抽样数 | 报 ISSUE 数 | 确认缺陷数 | 驳回/误报数 | 修复提交 |
| --- | ---: | ---: | ---: | ---: | --- |
| Stratum 1（本期变更 / 含 M） | {len(sample_changed)} | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| Stratum 2（存量未改） | {len(sample_unchanged)} | _TBD_ | _TBD_ | _TBD_ | _TBD_ |

## 2. 确认缺陷与修复去向

_待盲审与宿主复核完成后填入。_
"""
    report_path = (out_dir / f'sample-{tag}.md') if dry_run else (QUALITY_EVIDENCE / f'sample-{tag}.md')
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(report_md)
    print(json.dumps({**meta, 'scratch_dir': str(out_dir), 'report': str(report_path)}, ensure_ascii=False, indent=1))


def status():
    us = units()
    done = reviewed()
    a = sum((u['unit_id'], u['revision_key']) in done['A'] for u in us)
    b = sum((u['unit_id'], u['revision_key']) in done['B'] for u in us)
    m = sum((u['unit_id'], u['revision_key']) in done['M'] for u in us)
    p = pending(us, done, 'A')
    p_incl_m = sum((u['unit_id'], u['revision_key']) not in done['A'] for u in us)
    by = {}
    for u in p:
        by[u['occurrence']['translation_path']] = by.get(u['occurrence']['translation_path'], 0) + 1
    print(json.dumps({
        'release_required_units': len(us),
        'reviewed_A': a,
        'reviewed_B': b,
        'attested_M': m,
        'pending_A': len(p),
        'pending_AB_incl_M': p_incl_m,
        'pending_B_backfill': len(pending(us, done, 'B')),
        'pending_by_file': by,
        'next_sections': list(dict.fromkeys(u['occurrence']['section'] for u in p))[:8],
    }, ensure_ascii=False, indent=1))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)
    sp.add_parser('status')
    n = sp.add_parser('next'); n.add_argument('--max', type=int, default=MAX); n.add_argument('--path')
    p = sp.add_parser('prepare')
    p.add_argument('batch')
    p.add_argument('--max', type=int, default=MAX)
    p.add_argument('--path')
    p.add_argument('--units')
    p.add_argument('--from-diff')
    p.add_argument('--expand-runtime-keys', dest='expand_keys', action='store_true', default=None)
    p.add_argument('--no-expand-runtime-keys', dest='expand_keys', action='store_false')
    p.add_argument('--lane', choices=['A', 'B'])
    c = sp.add_parser('collect'); c.add_argument('batch'); c.add_argument('lane', choices=['A', 'B']); c.add_argument('raw')
    r = sp.add_parser('record'); r.add_argument('batch')
    s = sp.add_parser('strict'); s.add_argument('batch')
    sp.add_parser('compact')
    at = sp.add_parser('attest')
    at.add_argument('batch')
    at.add_argument('--units')
    at.add_argument('--all-pending', action='store_true')
    at.add_argument('--exclude')
    at.add_argument('--reason', required=True)
    t3 = sp.add_parser('sample-t3')
    t3.add_argument('tag')
    t3.add_argument('--since', required=True)
    t3.add_argument('--seed', type=int, required=True)
    t3.add_argument('--changed', type=int, default=30)
    t3.add_argument('--unchanged', type=int, default=30)
    t3.add_argument('--dry-run', action='store_true')

    a = ap.parse_args()
    if a.cmd == 'status':
        status()
    elif a.cmd == 'next':
        for u in select(units(), reviewed(), a.max, a.path):
            o = u['occurrence']; print(u['unit_id'][:12], o['section'], o['source_tag'], repr(o['source'][:60]))
    elif a.cmd == 'prepare':
        if not re.fullmatch(r'\d{4}', a.batch):
            raise SystemExit('batch must be 4 digits')
        prepare(a.batch, a.max, a.path, a.units, a.lane, a.from_diff, a.expand_keys)
    elif a.cmd == 'collect':
        collect(a.batch, a.lane, a.raw)
    elif a.cmd == 'strict':
        strict(a.batch)
    elif a.cmd == 'record':
        record(a.batch)
    elif a.cmd == 'compact':
        compact()
    elif a.cmd == 'attest':
        attest(a.batch, a.units, a.all_pending, a.exclude, a.reason)
    elif a.cmd == 'sample-t3':
        sample_t3(a.tag, a.since, a.seed, a.changed, a.unchanged, a.dry_run)


if __name__ == '__main__':
    main()
