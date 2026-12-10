"""Runner-pool classification and the deterministic bottleneck detector (pure functions, no I/O)."""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional

POOLS = ('Blacksmith Linux', 'Blacksmith macOS', 'GitHub Linux', 'GitHub macOS', 'GitHub Windows',
         'Self-hosted Linux', 'Self-hosted macOS', 'Self-hosted Windows')
STARVE_WAIT_S = 300
STARVE_QUEUED = 2


def runner_pool(labels: Iterable[str] = (), runner_name: Optional[str] = None) -> str:
    """One of POOLS from a job's ``runs-on`` labels (and runner name once assigned)."""
    ls = [str(x).lower() for x in (labels or []) if x]
    name = (runner_name or '').lower()
    blob = ' '.join(ls + [name])
    mac = any(x.startswith('macos') or x in ('osx', 'mac', 'macos', 'arm64-mac') for x in ls) or 'macos' in blob or 'mac-' in name
    win = any(x.startswith('windows') for x in ls) or 'windows' in blob
    os_name = 'macOS' if mac else 'Windows' if win else 'Linux'
    if 'blacksmith' in blob:
        return f'Blacksmith {os_name}' if os_name != 'Windows' else 'Blacksmith Linux'
    if 'self-hosted' in ls or (name and not name.startswith('github actions') and not any(
            x.startswith(('ubuntu', 'macos', 'windows')) for x in ls)):
        return f'Self-hosted {os_name}'
    return f'GitHub {os_name}'


def pool_short(pool: str) -> str:
    """'Blacksmith Linux' -> 'Linux', 'Self-hosted macOS' -> 'SH macOS' (KPI strip)."""
    vendor, _, os_name = pool.partition(' ')
    return {'Blacksmith': '', 'GitHub': 'GH ', 'Self-hosted': 'SH '}.get(vendor, '') + os_name


def _fmt_wait(s) -> str:
    s = int(s or 0)
    if s < 60:
        return f'{s}s'
    if s < 3600:
        return f'{s // 60}m'
    return f'{s // 3600}h {s % 3600 // 60}m'


def detect(repos: List[Dict], *, warn_wait_s: int, crit_wait_s: int) -> List[Dict]:
    """Bottlenecks across all repos, most severe first.

    1. ``poison_pill`` (red): a native merge-queue entry is UNMERGEABLE or has a failing check with >=1 entry behind it.
    2. ``main_health_red`` (red): the configured main-health workflow's latest completed run failed while PRs wait.
    3. ``runner_starvation`` (amber): a runner pool's queued jobs waited >= 5 min, or >= 2 are queued at once.
    4. ``long_wait`` (amber >= warn, red >= crit): the oldest alarmed entry of a repo has waited that long.
    """
    out: List[Dict] = []
    pools: Dict[str, Dict] = {}
    for r in repos:
        entries = r.get('entries') or []
        depth = len(entries)
        if r.get('mode') == 'native_mq':
            for e in sorted(entries, key=lambda x: x.get('position') or 0):
                behind = [x for x in entries if (x.get('position') or 0) > (e.get('position') or 0)]
                failing = (e.get('checks') or {}).get('failed') or []
                if (e.get('state') == 'UNMERGEABLE' or failing) and behind:
                    check = failing[0] if failing else None
                    why = f'failing check {check["name"]}' if check else 'unmergeable'
                    out.append(dict(kind='poison_pill', severity='red', repo=r['repo'], number=e.get('number'),
                                    url=(check or {}).get('url') or e.get('url'),
                                    title=f'#{e.get("number")} is blocking {len(behind)} PR{"s" if len(behind) != 1 else ""} in {r["repo"]}',
                                    detail=f'Queue position {e.get("position")} is {why}; entries behind it re-run once it is removed.'))
                    break
        mh = r.get('main_health') or {}
        if mh.get('state') == 'failure' and depth > 0:
            out.append(dict(kind='main_health_red', severity='red', repo=r['repo'], url=mh.get('url'),
                            title=f'{r["branch"]} health is red in {r["repo"]}',
                            detail=f'{mh.get("workflow") or "main health"} failed; {depth} queued item{"s" if depth != 1 else ""} '
                                   f'cannot land until {r["branch"]} is green.'))
        for pool, w in (r.get('runner_wait') or {}).items():
            agg = pools.setdefault(pool, dict(queued=0, max_wait_s=0, repos=set(), url=None))
            agg['queued'] += int(w.get('queued') or 0)
            if (w.get('max_wait_s') or 0) >= agg['max_wait_s']:
                agg['max_wait_s'] = int(w.get('max_wait_s') or 0)
                agg['url'] = w.get('url') or agg['url']
            if w.get('queued'):
                agg['repos'].add(r['repo'])
        alarmed = [e for e in entries if e.get('alarm', True) and e.get('wait_s') is not None]
        if alarmed:
            oldest = max(alarmed, key=lambda e: e['wait_s'])
            if oldest['wait_s'] >= warn_wait_s:
                sev = 'red' if oldest['wait_s'] >= crit_wait_s else 'amber'
                out.append(dict(kind='long_wait', severity=sev, repo=r['repo'], number=oldest.get('number'),
                                url=oldest.get('url'),
                                title=f'#{oldest.get("number")} has waited {_fmt_wait(oldest["wait_s"])} in {r["repo"]}',
                                detail=_long_wait_detail(oldest)))
    for pool, agg in sorted(pools.items()):
        if agg['queued'] and (agg['max_wait_s'] >= STARVE_WAIT_S or agg['queued'] >= STARVE_QUEUED):
            out.append(dict(kind='runner_starvation', severity='amber', pool=pool, url=agg['url'],
                            repo=sorted(agg['repos'])[0] if len(agg['repos']) == 1 else None,
                            title=f'{pool} runners are starved',
                            detail=f'{agg["queued"]} job{"s" if agg["queued"] != 1 else ""} queued, longest waiting '
                                   f'{_fmt_wait(agg["max_wait_s"])} ({", ".join(sorted(agg["repos"]))}).'))
    rank = {'red': 0, 'amber': 1}
    kind_rank = {'poison_pill': 0, 'main_health_red': 1, 'long_wait': 2, 'runner_starvation': 3}
    out.sort(key=lambda b: (rank.get(b['severity'], 2), kind_rank.get(b['kind'], 9)))
    return out


def _long_wait_detail(e):
    s = e.get('slowest')
    if s:
        return f'Slowest check: {s.get("name")} · {s.get("phase", "running")} {_fmt_wait(s.get("elapsed_s"))}'
    if e.get('hold_reason'):
        return str(e['hold_reason'])[:200]
    return f'State {e.get("state", "QUEUED").lower().replace("_", " ")}'
