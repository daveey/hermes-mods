"""Park wording, wait categories and section pip presentation."""
from __future__ import annotations

from _panel_model_common import (
    _relative,
    datetime,
    flat,
    number,
    obj,
    pacific,
    re,
    relative,
    short_dur,
    text,
)


_URL = re.compile(r'https?://[^\s)\]]+')
_HASHY = re.compile(r'\b(?:core|mods)?(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b(?:…|\.\.\.)?')
WAIT_MAX = 100  # one short phrase; the full text is a Details line
REASON_MIN = 32  # a clock row shows at least this much of its prerequisite, whatever the timer and location take
REASON_FULL = 500


def _recorded(wait):
    """The park's own structured facts (core `kanban_wait_info.park_semantics`), type-checked; absent on older cores."""
    def words(key):
        return flat(wait.get(key))[:REASON_FULL] if isinstance(wait.get(key), str) else ''
    watching = wait.get('watching')
    backstop = wait.get('backstop_at')
    return {'reason': words('prerequisite'), 'actor': words('next_actor'),
            'watching': [w for w in watching if isinstance(w, str)] if isinstance(watching, list) else [],
            'backstop': backstop if isinstance(backstop, (int, float)) and not isinstance(backstop, bool) and 0 < backstop < float('inf') else None}


def _withdraw_wait(v, *, preserve_category=True):
    """Withdraw a row's live producer authority (`wait_kind`, ETA) but keep its last-known wait category.

    `last_wait_kind` is colour only: the row box and the waiting pip keep the category the row last showed
    (a known CI wait stays blue), while the text says `status unknown · last known: …`. It never renders an
    ETA, never sets the header dot and never vouches that the producer is still live."""
    kind = v.pop('wait_kind', None) or v.get('last_wait_kind')
    v.pop('wait_eta', None)
    if kind and preserve_category:
        v['last_wait_kind'] = kind
    else:
        v.pop('last_wait_kind', None)


def wait_category(v):
    """The one colour category a waiting row or pip paints: its live wait kind, else its last-known one."""
    return v.get('wait_kind') or v.get('last_wait_kind')


# Row-box palette partitions (Desktop `pipCategory` paints the same pips): overdue triage red on any row,
# and waiting rows by wait category. Order is fixed so expiry recomputation and the hub agree.
_WAIT_PARTITION = {'agent': 'blue', 'ci': 'blue', 'clock': 'blue', 'card': 'blue', 'deploy': 'violet'}
_PARTITION_ORDER = ('red', 'blue', 'violet', 'plain')


def _partition(section, v):
    if v.get('attention') == 'triage_overdue':
        return 'red'
    return _WAIT_PARTITION.get(wait_category(v), 'plain') if section == 'waiting' else 'plain'


def section_pips(section, views):
    """One numbered square per row-box colour in a section, counting each displayed row exactly once.

    A waiting square carries `wait_kind` only when all of its rows hold live authority, else the
    last-known category (`last_wait_kind`, colour only). Mixed sections show several squares (two amber
    plus one blue, never three of one colour); their counts sum to the section count.
    """
    label = {'needs_you': 'needs you', 'running': 'running'}.get(section, section)
    parts = {}
    for v in views:
        parts.setdefault(_partition(section, v), []).append(v)
    pips = []
    for part in _PARTITION_ORDER:
        rows = parts.get(part)
        if not rows:
            continue
        pip = {'section': section, 'count': len(rows), 'label': label}
        if part == 'red':
            pip['attention'] = 'triage_overdue'
        elif part in ('blue', 'violet'):
            kinds = [wait_category(v) for v in rows]
            kind = 'agent' if 'agent' in kinds else kinds[0]
            pip['wait_kind' if all(v.get('wait_kind') for v in rows) else 'last_wait_kind'] = kind
        pips.append(pip)
    return pips


def _drop_park(v, park_lines):
    """Withdraw a row's current park attestation: exactly the park's own Details lines, never a diagnostic's."""
    v.pop('wait_reason', None)
    v.pop('wait_next_actor', None)
    v['details'] = [d for d in v['details'] if d not in park_lines]


def clock_line(clock, location=''):
    """`waiting on <reason> · <timer>`: the reason takes what the timer and location leave of WAIT_MAX (never
    under REASON_MIN); the timer and location are never clipped. No reason says so instead of naming a cause."""
    reason, tail = flat(_HASHY.sub('', _URL.sub('', clock['reason']))), clock['tail']
    if not reason:
        return f'waiting · reason unavailable · {tail}{location}'
    room = max(REASON_MIN, WAIT_MAX - len('waiting on  · ') - len(_relative._TOKEN.sub('00h 00m', tail)) - len(location))
    if len(reason) > room:
        reason = reason[:room - 1].rstrip() + '…'
    return f'waiting on {reason} · {tail}{location}'


def _pr_number(row, urls, on):
    """The PR a CI wait is about: the card's own pr_url, a /pull/N link in the wait, else the one PR its title names."""
    for blob in (text(row.get('pr_url')), *urls):
        m = re.search(r'/pull/(\d+)', blob)
        if m:
            return m[1]
    found = {g for m in re.finditer(r'\bPRs?\s*#?(\d+)|#(\d{3,6})\b', f'{on} {text(row.get("title"))}') for g in m.groups() if g}
    return found.pop() if len(found) == 1 else ''


def _deploy_target(row, urls, on):
    """` · <repo> PR #N` for a deploy wait on a PR, else ` · <the producer's named target>`, else ''.

    Hashes and URLs never inline (they stay in the Details `Waiting on:` line); the target is clipped short.
    """
    for blob in (*urls, text(row.get('pr_url'))):
        m = re.search(r'github\.com/[^/\s]+/([^/\s]+)/pull/(\d+)', blob)
        if m:
            return f' · {m[1]} PR #{m[2]}'
    pr = _pr_number(row, urls, on)
    if pr:
        return f' · PR #{pr}'
    body = flat(_HASHY.sub('', _URL.sub('', re.sub(r'^deploy\b', '', on, flags=re.I))))
    body = re.sub(r'\s{2,}', ' ', body.replace('…', ' ')).strip(' ·:;,')
    while (shorter := re.sub(r'\s+(?:for|and|/|·)$', '', body).strip(' ·:;,')) != body:
        body = shorter  # a removed hash leaves its connective dangling
    if len(body) > WAIT_MAX:
        body = body[:WAIT_MAX - 1].rstrip() + '…'
    return f' · {body}' if body else ''


def wait_info(row, now, *, wire=False):
    """What a parked card waits on, as one short human phrase.

    Returns `{text, raw, urls}`: `text` for the row line, `raw` the producer's own wording (a Details line, only
    when it differs), `urls` for an Open action. Never inlines a URL, commit hash or run reference.
    """
    wait = obj(row.get('wait'))
    eta = {k: wait.get(k) for k in ('waited_since', 'expected_s', 'estimate_source')}
    on = text(wait.get('waiting_on'))
    since = number(wait.get('waiting_since'))
    if not on:
        return {'text': '', 'raw': '', 'urls': []}
    match = re.match(r'the clock until (\d{4}-\d\d-\d\d) (\d\d:\d\d) UTC\b', on)
    recorded = _recorded(wait)
    if match:
        try:
            due = datetime.fromisoformat(f'{match[1]}T{match[2]}:00+00:00').timestamp()
        except (ValueError, OverflowError, OSError):
            return {'text': 'waiting · reason unavailable (invalid clock)', 'raw': on, 'urls': []}
        # The prerequisite is the producer's own `awaiting.why`; the clock is only when it is next checked.
        # Cores before `park_semantics` carry it inside balanced parentheses.
        rest = on[match.end():].strip()
        legacy, depth = '', 0
        for i, char in enumerate(rest if rest.startswith('(') else ''):
            depth += (char == '(') - (char == ')')
            if depth == 0:
                legacy = flat(rest[1:i])[:REASON_FULL]
                break
        reason = recorded['reason'] or legacy
        # Only core names who ends the wait. An older core's label cannot tell a plain timer from an event watch
        # with a clock backstop, so the actor stays unknown rather than defaulting to the clock.
        actor = recorded['actor']
        backstop = bool(recorded['backstop'])
        watched = recorded['watching']
        watch = (f'watching {len(watched)} card{"" if len(watched) == 1 else "s"}' if watched else
                 'watching ' + actor.split(' (')[0] if backstop and actor else '')
        age = f'{relative(since, "elapsed") if wire else short_dur(now - since)}' if 0 < since <= now else ''
        if due >= now:
            timer = f'{relative(due, "remaining") if wire else short_dur(due - now)} left ({"backstop" if backstop else "until"} {pacific(due)})'
        else:
            timer = f'{"⚠ " if now - due >= 1800 else ""}overdue by {relative(due, "elapsed") if wire else short_dur(now - due)} ({"backstop " if backstop else ""}was due {pacific(due)})'
        clock = {'reason': reason, 'tail': ' · '.join(p for p in (watch, age, timer) if p)}
        return {'text': clock_line(clock), 'clock': clock, 'raw': on if on != match[0] and not recorded['reason'] else '',
                'urls': [], 'kind': 'clock', 'eta': eta, 'prerequisite': reason, 'next_actor': actor,
                'next_check': f'{"clock backstop" if backstop else "the clock"} at {pacific(due)}'}
    urls = [u.rstrip('.,;') for u in _URL.findall(on)]
    age = f' · {relative(since, "elapsed") if wire else short_dur(now - since)}' if 0 < since <= now else ''
    head = re.match(r'(ci|deploy)\b', on, re.I)
    kind = head[1].lower() if head else ''
    if head and head[1].lower() == 'ci':
        pr = _pr_number(row, urls, on)
        phrase = 'waiting on CI' + (f' · PR #{pr}' if pr else '')
    elif head:
        # Name what is being deployed: "waiting on deploy" alone does not say which PR or service it is.
        phrase = ('waiting on hub deploy' if re.search(r'\bhub\b', on, re.I) else 'waiting on deploy') + _deploy_target(row, urls, on)
    elif primary := re.match(r'(?:producer\s+)?card\s+(t_[0-9a-f]+)\b', on, re.I):
        phrase = 'waiting on an update' if primary[1] == row.get('id') else 'waiting on parent card'
    elif re.search(r'\bt_[0-9a-f]+\b|\blocal:|\bPID\s*\d+|\S+\.service\b', on, re.I):
        phrase = 'waiting on external work' if re.match(r'external\b', on, re.I) else 'waiting on agent work'
    else:
        body = flat(_HASHY.sub('', _URL.sub('', on)))
        body = re.sub(r'\s+(?:for|and|/|·)\s*$', '', re.sub(r'\s{2,}', ' ', body)).strip()
        if len(body) > WAIT_MAX:
            body = body[:WAIT_MAX - 1].rstrip() + '…'
        phrase = f'waiting on {body}' if body else 'waiting'
    return {'text': phrase + age, 'raw': on, 'urls': urls[:1], **({'kind': kind, 'eta': eta} if kind else {}),
            **({'prerequisite': recorded['reason']} if recorded['reason'] else {}),
            **({'next_actor': recorded['actor']} if recorded['actor'] else {})}


# Matches Desktop DEFERRED_THRESHOLD_S: a root clock further out than this is an intentional deferral.
DEFERRED_ANCESTOR_S = 48 * 3600


def wait_phrase(row, now):
    return wait_info(row, now)['text']


