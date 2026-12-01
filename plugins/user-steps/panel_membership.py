"""Read-only complete-membership inputs for the panel remote reconciliation memo.

This is an invalidation key, NOT a projection or evidence of release. No cached
membership list, DB mtime, WAL signature or global revision can certify it.
ActionStore request/binding/operation dependencies belong to the caller's key.
"""
from contextlib import closing, contextmanager, nullcontext
import hashlib
import json
import math
import sqlite3
import threading
from collections import OrderedDict


# An accelerator for decoding, never a membership/absence certificate. Every
# capture still reads every current publication and hashes its complete bytes.
# Keep only compact metadata, not task bodies or live SQLite connections.
_INVENTORY_MAX = 65536
_INVENTORY = OrderedDict()
_INVENTORY_LOCK = threading.Lock()


def _stage(timing, name):
    return timing.stage(name) if timing is not None else nullcontext()


@contextmanager
def _inventory_lock(timing):
    with _stage(timing, 'inventory_lock_sample'):
        _INVENTORY_LOCK.acquire()
    try:
        yield
    finally:
        _INVENTORY_LOCK.release()


def _inventory_digest(raw):
    # hashlib releases the GIL for inputs >=2048 bytes. A full replica has tens
    # of thousands of such publications; preserve SHA-256 exactly without a
    # native handoff per row when other serve threads are CPU busy.
    raw = raw if isinstance(raw, bytes) else raw.encode()
    if len(raw) <= 2047:
        return hashlib.sha256(raw).digest()
    digest = hashlib.sha256()
    view = memoryview(raw)
    for offset in range(0, len(raw), 2047):
        digest.update(view[offset:offset + 2047])
    return digest.digest()


def _inventory(raw, key, gateway, profile, linked_sessions, storage_type=None):
    # Bare-lock/cache path remains the pre-instrumentation path; only digest
    # scheduling changes (same bytes, algorithm and storage-class qualification).
    digest = _inventory_digest(raw)
    cache_key = (digest, storage_type, key, gateway, profile, linked_sessions)
    with _INVENTORY_LOCK:
        value = _INVENTORY.get(cache_key)
        if value is not None:
            _INVENTORY.move_to_end(cache_key)
            return value
    # Preserve sqlite's original TEXT -> strict UTF-8 -> json.loads(str)
    # semantics. json.loads(bytes) would accept a BOM and lone surrogates that
    # the TEXT reader rejects. Storage class also qualifies warm cache entries.
    if storage_type == 'text':
        raw = raw.decode('utf-8')
    task = _object(raw)
    parts = key.split('/')
    if len(parts) not in (2, 3) or not all(parts) or task.get('id') != parts[-1]:
        raise ValueError('unknown replica identity')
    value = ((parts[-2], parts[-1]), task.get('created_at'),
             frozenset(linked_sessions(task, gateway, profile)))
    with _INVENTORY_LOCK:
        _INVENTORY[cache_key] = value
        _INVENTORY.move_to_end(cache_key)
        while len(_INVENTORY) > _INVENTORY_MAX:
            _INVENTORY.popitem(last=False)
    return value


def _inventory_sampled(raw, key, gateway, profile, linked_sessions, storage_type, timing):
    with _stage(timing, 'inventory_hash_sample'):
        digest = _inventory_digest(raw)
    cache_key = (digest, storage_type, key, gateway, profile, linked_sessions)
    with _inventory_lock(timing):
        value = _INVENTORY.get(cache_key)
        if value is not None:
            _INVENTORY.move_to_end(cache_key)
            return value
    # Preserve sqlite's original TEXT -> strict UTF-8 -> json.loads(str)
    # semantics. json.loads(bytes) would accept a BOM and lone surrogates that
    # the TEXT reader rejects. Storage class also qualifies warm cache entries.
    with _stage(timing, 'inventory_decode_sample'):
        if storage_type == 'text':
            raw = raw.decode('utf-8')
        task = _object(raw)
        parts = key.split('/')
        if len(parts) not in (2, 3) or not all(parts) or task.get('id') != parts[-1]:
            raise ValueError('unknown replica identity')
        value = ((parts[-2], parts[-1]), task.get('created_at'),
                 frozenset(linked_sessions(task, gateway, profile)))
    with _inventory_lock(timing):
        _INVENTORY[cache_key] = value
        _INVENTORY.move_to_end(cache_key)
        while len(_INVENTORY) > _INVENTORY_MAX:
            _INVENTORY.popitem(last=False)
    return value

def _inventory_rows(replica):
    """Read every current byte in the caller's transaction, 1024 rows per hop.

    SQLite concatenation preserves bytes, including NUL/invalid UTF-8: only the
    small JSON header is text. CAST the final packet to BLOB before the driver
    sees it. Length framing is unambiguous even when a payload contains headers.
    This is transport batching, never a cached membership/absence certificate.
    """
    if replica.execute('PRAGMA encoding').fetchone()[0] != 'UTF-8':
        # SQLite concatenation is database-encoding-sensitive. Preserve the
        # original CAST/driver path on legacy non-UTF-8 databases.
        yield from replica.execute(
            "SELECT gw,key,CAST(data AS BLOB),version,typeof(data) FROM replica WHERE coll='tasks'")
        return
    last = None
    while True:
        where = '' if last is None else ' AND rowid > ?'
        query = (
            "SELECT CAST(group_concat(json_array(scan_rowid,gw,key,version,typeof(data),"
            "coalesce(length(CAST(data AS BLOB)),0)) || char(10) || "
            "coalesce(CAST(data AS BLOB),x''), '') AS BLOB) FROM "
            "(SELECT rowid AS scan_rowid,gw,key,data,version FROM replica "
            "WHERE coll='tasks'" + where + " ORDER BY rowid LIMIT 1024)")
        try:
            packet = replica.execute(query, () if last is None else (last,)).fetchone()[0]
        except sqlite3.Error:
            if last is not None:
                raise
            # Optional old schemas/SQLite features retain the original complete
            # reader. Never restart after yielding a prefix of the inventory.
            yield from replica.execute(
                "SELECT gw,key,CAST(data AS BLOB),version,typeof(data) FROM replica WHERE coll='tasks'")
            return
        if packet is None:
            return
        if not isinstance(packet, bytes) or not packet:
            raise ValueError('invalid inventory packet')
        offset = 0
        while offset < len(packet):
            end = packet.index(b'\n', offset)
            rid, gw, key, version, storage_type, size = json.loads(packet[offset:end])
            if (type(rid) is not int or last is not None and rid <= last
                    or type(size) is not int or size < 0):
                raise ValueError('invalid inventory frame')
            offset = end + 1
            end = offset + size
            if end > len(packet):
                raise ValueError('truncated inventory frame')
            raw = packet[offset:end] if storage_type != 'null' else None
            offset, last = end, rid
            yield gw, key, raw, version, storage_type


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _known_task(task):
    return (task.get('status') in ('todo', 'ready', 'running', 'scheduled',
                                  'review', 'blocked', 'triage', 'done', 'archived')
            and not task.get('stale') and not task.get('partial_source_unknown'))


def _object(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError('object required')
    return value


def _aliases(conn, session, step_sql, cap):
    """Canonical continuation edges only; forks/delegates are not aliases."""
    found = set()
    todo = [session]
    edges = set()
    while todo:
        sid = todo.pop()
        if sid in found:
            continue
        if len(found) >= cap:
            raise ValueError('compression lineage truncated')
        row = conn.execute('SELECT parent_session_id FROM sessions WHERE id=?', (sid,)).fetchone()
        if row is None:
            raise ValueError('session missing')
        found.add(sid)
        child = conn.execute(step_sql, (sid,)).fetchone()
        if child:
            edges.add((sid, child[0]))
            todo.append(child[0])
        if row[0]:
            parent = conn.execute(step_sql, (row[0],)).fetchone()
            if parent and parent[0] == sid:
                edges.add((row[0], sid))
                if row[0] not in found:
                    todo.append(row[0])
    forward = dict(edges)
    for sid in found:
        seen = set()
        while sid in forward:
            if sid in seen:
                raise ValueError('compression cycle')
            seen.add(sid)
            sid = forward[sid]
    return sorted(found), sorted(edges)


def _fresh(value, now, window):
    return (type(value) in (int, float) and math.isfinite(value)
            and value > 0 and 0 <= now - value <= window)


def _shadows(paths, *, connect, gateway, profile, aliases, obligations, now, window):
    """Complete origin-scoped shadow inventory, not the reader's last-good cache.

    Owner labels are ledger-derived in replica_cards. Only an exact, current
    binding can vouch for a selected shadow; default-profile guesses cannot.
    Every configured board must be readable and fresh, including empty boards.
    """
    captured = []
    for board, path in paths:
        with closing(connect(path, timeout=.5)) as conn:
            conn.execute('BEGIN')
            pulled = conn.execute('SELECT pulled_at FROM kanban_sync_state').fetchall()
            if len(pulled) != 1 or not _fresh(pulled[0][0], now, window):
                raise ValueError('unknown shadow freshness')
            conn.execute('SELECT id,title,status,assignee,created_at,started_at,priority,'
                         'block_kind,human_request,created_on FROM tasks LIMIT 0')
            conn.execute('SELECT task_id,chat_gateway,chat_profile,chat_session,kind,released '
                         'FROM task_chat_links LIMIT 0')
            links = conn.execute(
                'SELECT * FROM task_chat_links WHERE chat_gateway=? AND chat_profile=? '
                'AND chat_session IN (SELECT value FROM json_each(?))',
                (gateway, profile, _json(aliases)))
            names = [col[0] for col in links.description]
            links = [dict(zip(names, row)) for row in links.fetchall()]
            tasks = []
            for link in links:
                if link.get('released') not in (0, 1) or not link.get('task_id'):
                    raise ValueError('unknown shadow link')
                row = conn.execute('SELECT * FROM tasks WHERE id=?', (link['task_id'],))
                names = [col[0] for col in row.description]
                raw = row.fetchone()
                task = dict(zip(names, raw)) if raw is not None else None
                tasks.append(task)
                # Local cards do not enter replica_cards' remote membership.
                if task is not None and task.get('created_on') == gateway:
                    continue
                if link['released']:
                    continue
                if task is None or not _known_task(task):
                    raise ValueError('unknown shadow task')
                matches = [b for b, resolved, _, _, released, _ in obligations
                           if not released and b['owner']['board'] == board
                           and b['owner']['task_id'] == link['task_id']
                           and (b['origin']['session'] == link['chat_session']
                                or resolved == link['chat_session'])]
                owners = {(b['owner']['gateway'], b['owner']['profile']) for b in matches}
                if len(owners) != 1 or next(iter(owners))[0] != task.get('created_on'):
                    raise ValueError('shadow owner/binding mismatch')
            captured.append([board, sorted(links, key=_json), sorted(tasks, key=_json)])
    return sorted(captured, key=_json)


def capture(owner, *, gateway, state_path, replica_path, ledger_path, connect,
            step_sql, chain_cap, linked_sessions, validate_binding,
            scope_heartbeats, now, shadow_paths=None, shadow_window=180.0,
            display_cards=None, timing=None):
    """Return a stable digest, or None when complete inputs cannot be vouched for.

    Each database is read in a bounded read transaction and closed before return.
    The caller captures BEFORE work and must retain a non-sliding full-pass ceiling.
    Required files/tables, including an initialized empty ledger, must exist.
    Rows without provable ownership fail closed rather than becoming empty input.
    """
    if timing is not None:
        opener = connect
        def connect(path, **kwargs):
            label = ('state_sqlite' if path == state_path else
                     'ledger_sqlite' if path == ledger_path else
                     'replica_sqlite' if path == replica_path else 'shadow_sqlite')
            return timing.connect(opener, path, label, **kwargs)
    try:
        profile, session = owner['profile'], owner['storedSessionId']
        if not all(isinstance(v, str) and v for v in (gateway, profile, session)):
            return None
        with closing(connect(state_path, timeout=.5)) as state:
            state.execute('BEGIN')
            aliases, edges = _aliases(state, session, step_sql, chain_cap)
        alias_set = set(aliases)
        obligations, receipts, hashes = [], [], set()
        with closing(connect(ledger_path, timeout=.5)) as ledger:
            ledger.execute('BEGIN')
            for row in ledger.execute('SELECT binding_json,resolved_session,task_json,'
                                      'observation_version,released,binding_hash FROM origin_obligations'):
                raw, resolved, task_raw, version, released, digest = row
                binding = _object(raw)
                validate_binding(binding)
                origin, target = binding['origin'], binding['owner']
                if (origin['gateway'], origin['profile']) != (gateway, profile):
                    continue
                if origin['session'] not in alias_set and resolved not in alias_set:
                    continue
                task = _object(task_raw)
                if not _known_task(task) or type(version) is not int or version < 1 or released not in (0, 1):
                    return None
                obligations.append([binding, resolved, task, version, released, digest])
                hashes.add(digest)

            for digest, raw in ledger.execute('SELECT binding_hash,receipt_json FROM origin_receipts'):
                if digest in hashes:
                    receipts.append([digest, _object(raw)])
        # This verdict needs only the already captured ledger. Do not decode
        # every remote task for an owner this remote-only key cannot certify.
        if any((b[0]['owner']['gateway'], b[0]['owner']['profile']) == (gateway, profile)
               for b in obligations):
            return None
        with closing(connect(replica_path, timeout=.5)) as replica:
            replica.execute('BEGIN')
            meta = dict(replica.execute("SELECT k,v FROM meta WHERE k IN ('gateway','last_ok','offline_since')"))
            if meta.get('gateway') != gateway or meta.get('offline_since'):
                return None
            if not _fresh(float(meta.get('last_ok', 'nan')), now, 180):
                return None
            # Cheap exact-owner preflight in this same read transaction. Unknown
            # retained observations must remain unknown, but need no global scan.
            for binding, _, task, version, _, _ in obligations:
                current = replica.execute(
                    "SELECT data,version FROM replica WHERE coll='tasks' AND gw=? AND key=?",
                    (binding['owner']['gateway'], binding['task_record_key'])).fetchone()
                if current is None or (_object(current[0]), current[1]) != (task, version):
                    return None
            # Read all membership links, not just previously known task IDs. The
            # selected inventory must see arrivals, removals and legacy twins.
            candidates, direct = [], set()
            with _stage(timing, 'inventory_scan'):
                for index, (gw, key, raw, version, storage_type) in enumerate(_inventory_rows(replica)):
                    # Keep full scans unchanged; row-level hash/decode/lock
                    # attribution is a systematic 1/64 sample to bound overhead.
                    if timing is not None and index % 64 == 0:
                        identity, created, sessions = _inventory_sampled(
                            raw, key, gateway, profile, linked_sessions, storage_type, timing)
                    else:
                        identity, created, sessions = _inventory(
                            raw, key, gateway, profile, linked_sessions, storage_type)
                    candidates.append((gw, key, version, identity, created))
                    if alias_set.intersection(sessions):
                        direct.add((gw, key))
            # Retained ledger payloads are not current just because their scope
            # is live. Require the exact owner publication, version AND content,
            # as the canonical projector does before accepting an observation.
            # Missing/re-homed records stay conservatively unknown: this capture
            # must not refresh the ledger or duplicate its release/rehome policy.
            def publication(gw, key):
                row = replica.execute("SELECT data,version FROM replica "
                                      "WHERE gw=? AND coll='tasks' AND key=?", (gw, key)).fetchone()
                return (_object(row[0]), row[1]) if row is not None else None

            for binding, _, task, version, released, _ in obligations:
                if task['status'] in ('done', 'archived'):
                    from hermes_cli.kanban_origin_ledger import _owner_evidence
                    evidence = _owner_evidence(task)
                    if not (released and evidence.get('verified') is True
                            or task['status'] == 'archived' and evidence):
                        return None
            exact = direct | {(b[0]['owner']['gateway'], b[0]['task_record_key']) for b in obligations}
            seeds = [(b[0]['owner']['gateway'], (b[0]['owner']['board'], b[0]['owner']['task_id']),
                      b[2].get('created_at')) for b in obligations]
            seeds.extend((gw, identity, created)
                         for gw, key, _, identity, created in candidates if (gw, key) in direct)
            def relevant(gw, key, identity, created):
                if (gw, key) in exact:
                    return True
                for source_gw, seed_identity, seed_created in seeds:
                    if identity != seed_identity:
                        continue
                    # An unqualified twin might carry this chat's link after
                    # canonical folding. Unknown identity must not certify absence.
                    if gw == source_gw and len(key.split('/')) == 2:
                        return True
                    # Re-homes require the same non-null creation identity, not
                    # merely an ID reused in another gateway/profile's chat.
                    if seed_created is not None and created == seed_created:
                        return True
                return False
            rows = []
            for gw, key, version, identity, created in candidates:
                if relevant(gw, key, identity, created):
                    current = publication(gw, key)
                    if current is None:
                        return None
                    rows.append([gw, key, current[0], version])
            for gw, key, task, version in rows:
                if (len(key.split('/')) != 3 or type(version) is not int or version < 1
                        or not _known_task(task)):
                    return None
            scopes = {(gw, key.split('/')[0], key.split('/')[1]) for gw, key, _, _ in rows
                      if len(key.split('/')) == 3}
            scopes.update((b[0]['owner']['gateway'], b[0]['owner']['profile'], b[0]['owner']['board'])
                          for b in obligations)
            infos = replica.execute("SELECT gw,data FROM replica WHERE coll='gateway' AND key='info'").fetchall()
            beats = scope_heartbeats(infos)
            # Unknown or expired owner evidence never certifies unchanged input.
            # Healthy heartbeat refreshes are observational, not semantic churn.
            for scope in scopes:
                beat = beats.get(scope)
                if beat is None or not _fresh(beat[0], now, beat[1]):
                    return None
            # Scope presence/state is covered by the strict heartbeat verdict;
            # preserve all other relevant owner-info semantics, not other scopes.
            info_inputs = []
            for gw, raw in infos:
                wanted = {(p, b) for g, p, b in scopes if g == gw}
                if not wanted:
                    continue
                info = _object(raw)
                selected = []
                for scope in info['task_scopes']:
                    if (scope.get('profile'), scope.get('board')) in wanted:
                        selected.append({k: v for k, v in scope.items() if k != 'observed_at'})
                info_inputs.append([gw, selected])
        shadows = None if shadow_paths is None else _shadows(
            shadow_paths, connect=connect, gateway=gateway, profile=profile,
            aliases=aliases, obligations=obligations, now=now, window=shadow_window)
        display = None
        if shadow_paths is not None:
            # linked_cards uses stale_ok=True. Its retained origin projection can
            # lag the stores above, so its own semantic input must also be keyed:
            # a later cache/facts publication must not be swallowed by a memo hit.
            if not isinstance(display_cards, list) or any(not isinstance(c, dict) for c in display_cards):
                return None
            identities = {(b[0]['owner']['board'], b[0]['owner']['task_id']) for b in obligations}
            identities.update((board, link['task_id']) for board, links, _ in shadows for link in links)
            display = []
            for card in display_cards:
                if (card.get('session') not in alias_set and card.get('origin_session') not in alias_set
                        and (card.get('board'), card.get('id')) not in identities):
                    continue
                if not _known_task(card):
                    return None
                display.append({k: v for k, v in card.items() if k != 'synced_at'})
            display.sort(key=_json)
        payload = [2, gateway, profile, session, aliases, edges,
                   sorted(obligations, key=_json), sorted(receipts, key=_json),
                   sorted(rows, key=_json), sorted(info_inputs, key=_json), shadows, display]
        with _stage(timing, 'membership_digest'):
            return hashlib.sha256(_json(payload).encode()).hexdigest()
    except Exception:
        # Optional core/version differences and every unavailable input fail closed.
        return None


def unchanged(previous, current):
    """Unknown/absent captures are always changed, including None -> None."""
    return (isinstance(previous, str) and len(previous) == 64
            and isinstance(current, str) and current == previous)


def for_remote(remote, owner, *, now, view):
    """Production adapter, resolving stores from trusted local installation state."""
    try:
        from hermes_cli import aurora_kanban as _ak

        if _ak.is_primary() or _ak.is_enabled():
            return None
    except Exception:
        import os as _os
        if _os.environ.get('HERMES_AURORA_PRIMARY', '').strip().lower() in ('1', 'true', 'yes', 'on'):
            return None
    try:
        from hermes_cli import kanban_db_sync
        shadow_paths, shadow_window, display_cards = None, 180.0, None
        gateway = remote.gateway()
        if kanban_db_sync.sync_config().get('links_reader') == 'replica':
            from hermes_cli import kanban_sync_client, kanban_chat_links, kanban_session_activity
            from hermes_cli.profiles import get_active_profile_name
            if (kanban_sync_client.load_identity().gateway != gateway
                    or get_active_profile_name() != owner['profile']):
                return None
            shadow_paths = [(board, kanban_sync_client.shadow_path(board))
                            for board, _ in kanban_sync_client.board_paths()]
            shadow_window = kanban_chat_links._stale_after_s()
            display_cards = kanban_session_activity._remote_links(stale_ok=True)
        from hermes_constants import get_hermes_home
        from hermes_state_compression import _CHAIN_STEP_SQL, _CHAIN_CAP
        from hermes_cli.kanban_replica_projection import linked_sessions
        from hermes_cli.kanban_origin_ledger import validate_binding
        from hermes_cli.kanban_scope_heartbeat import scope_heartbeats
        return capture(owner, gateway=gateway,
                       state_path=remote.mirror.core._state_db(), replica_path=view.db_path(),
                       ledger_path=get_hermes_home() / 'kanban' / 'origin-ledger.db',
                       connect=remote.mirror.core._ro_connect, step_sql=_CHAIN_STEP_SQL,
                       chain_cap=_CHAIN_CAP, linked_sessions=linked_sessions,
                       validate_binding=validate_binding, scope_heartbeats=scope_heartbeats, now=now,
                       shadow_paths=shadow_paths, shadow_window=shadow_window, display_cards=display_cards,
                       timing=remote.mirror.panel_timing())
    except Exception:
        return None
