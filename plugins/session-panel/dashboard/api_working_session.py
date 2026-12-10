# Working-session materialization and card action HTTP routes.
# Loaded in plugin_api's generation-local namespace (see its compatibility contract).
class OpenWorkingSessionBody(BaseModel):
    cardId: Optional[str] = Field(default=None, max_length=256)
    card_id: Optional[str] = Field(default=None, max_length=256)
    repoPath: Optional[str] = Field(default=None, max_length=1024)
    repo_path: Optional[str] = Field(default=None, max_length=1024)
    wipBranch: Optional[str] = Field(default=None, max_length=256)
    wip_branch: Optional[str] = Field(default=None, max_length=256)
    cwd: Optional[str] = Field(default=None, max_length=1024)


def _normalize_git_remote_identity(raw_url: str) -> str:
    """Normalize git remote URLs without equating distinct filesystem paths, SSH path roots, or ports."""
    import urllib.parse

    u = str(raw_url or '').strip()
    if not u:
        return ''
    default_ports = {'ssh': 22, 'http': 80, 'https': 443}
    known_hosting = {'github.com', 'gitlab.com', 'bitbucket.org'}

    # SCP-style SSH syntax: user@host:rel_or_abs_path (no '://')
    if '@' in u and ':' in u and '://' not in u and not u.startswith(('/', './', '../', '~')):
        user_host, path_raw = u.split(':', 1)
        user_part, host_raw = user_host.rsplit('@', 1)
        host_part = host_raw.lower()
        clean_path = path_raw.rstrip('/')
        if host_part in known_hosting and user_part in ('', 'git'):
            slug = clean_path.lstrip('/')
            if slug.endswith('.git'):
                slug = slug[:-4]
            return f"hosting:{host_part}/{slug.lower()}"
        auth_prefix = f"{user_part}@" if user_part else ""
        return f"scp://{auth_prefix}{host_part}:{clean_path}"

    if '://' in u:
        try:
            parsed = urllib.parse.urlparse(u)
            scheme = (parsed.scheme or '').lower()
            if scheme == 'file':
                p_str = urllib.parse.unquote(parsed.path or '')
                if not p_str:
                    return ''
                try:
                    return f"file://{Path(p_str).resolve()}"
                except OSError:
                    return f"file://{p_str.rstrip('/')}"
            host_part = (parsed.hostname or '').lower()
            user_part = parsed.username or ''
            port = parsed.port
        except ValueError:
            return ''
        is_default_port = port is None or port == default_ports.get(scheme)
        host_with_port = host_part if is_default_port else f"{host_part}:{port}"
        raw_path = (parsed.path or '').rstrip('/')
        if (
            host_part in known_hosting
            and is_default_port
            and scheme in ('ssh', 'https', 'http')
            and (scheme != 'ssh' or user_part in ('', 'git'))
        ):
            slug = raw_path.lstrip('/')
            if slug.endswith('.git'):
                slug = slug[:-4]
            return f"hosting:{host_part}/{slug.lower()}"
        auth_prefix = f"{user_part}@" if user_part else ""
        return f"{scheme}://{auth_prefix}{host_with_port}{raw_path}"

    p = Path(u).expanduser()
    if p.is_absolute() or u.startswith(('./', '../', '~')):
        try:
            return f"file://{p.resolve()}"
        except OSError:
            return f"file://{u.rstrip('/')}"
    return f"raw:{u}"


def _sanitize_remote_url_for_display(repo_url: str) -> str:
    from urllib.parse import urlsplit, urlunsplit

    u = (repo_url or '').strip()
    if not u:
        return ''
    if '://' in u:
        try:
            parts = urlsplit(u)
        except ValueError:
            return '<redacted-url>'
        netloc = parts.netloc.rsplit('@', 1)[-1] if '@' in parts.netloc else parts.netloc
        return urlunsplit((parts.scheme, netloc, parts.path, '', ''))
    m_scp = re.match(r'^([^@/\s]+)@([^:/\s]+:.*)$', u)
    if m_scp and ':' in m_scp.group(1):
        user = m_scp.group(1).split(':', 1)[0]
        return f'{user}@{m_scp.group(2)}' if user else m_scp.group(2)
    return u


def _repo_slug_from_remote_url(repo_url: str) -> str:
    """Extract canonical repository basename from URL or SCP remote string (stripping query, fragment, and .git)."""
    from urllib.parse import urlsplit

    u = (repo_url or '').strip()
    if not u:
        return ''
    if '://' in u:
        try:
            raw_path = urlsplit(u).path or ''
        except ValueError:
            return ''
    else:
        m_scp = re.match(r'^(?:[^@/\s]+@)?[^:/\s]+:(?!//)(.+)$', u)
        raw_path = m_scp.group(1) if m_scp else u
    seg = raw_path.rstrip('/').rsplit('/', 1)[-1].strip()
    if seg.endswith('.git'):
        seg = seg[:-4].strip()
    if not seg or seg in ('.', '..') or '/' in seg or '\\' in seg:
        return ''
    return seg


def _checkout_matches_repo_url(checkout: Path, expected_repo_url: str) -> bool:
    """Verify a local git checkout's origin remote matches ``expected_repo_url`` before takeover."""
    import subprocess as _sp

    expected_id = _normalize_git_remote_identity(expected_repo_url)
    if not expected_id or not (checkout / '.git').exists():
        return False
    try:
        proc = _sp.run(
            ['git', '-C', str(checkout), 'remote', 'get-url', 'origin'],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except Exception:
        return False
    if proc.returncode != 0 or not proc.stdout.strip():
        return False
    actual_id = _normalize_git_remote_identity(proc.stdout.strip())
    return bool(actual_id and actual_id == expected_id)


def _try_materialize_takeover_worktree(
    card_id: str,
    *,
    repo_path: Optional[str] = None,
    wip_branch: Optional[str] = None,
    timeout_s: float = 25.0,
) -> tuple[Optional[str], Optional[str]]:
    """Materialize ~/code/_card_wt/<card_id> via plugins/session-panel/takeover.py, returning (worktree_path, error)."""
    import signal as _sig
    import subprocess as _sp

    if not (repo_path and str(repo_path).strip()):
        return None, None
    cand_repo = Path(str(repo_path).strip()).expanduser()
    if not (cand_repo / '.git').exists():
        return None, f'Checkout not found: {cand_repo}'

    candidates = (
        Path(__file__).resolve().parents[1] / 'takeover.py',
        Path.home() / 'code' / 'hermes-mods' / 'plugins' / 'session-panel' / 'takeover.py',
        Path.home() / '.hermes' / 'plugins' / 'session-panel' / 'takeover.py',
    )
    script = next((p for p in candidates if p.is_file()), None)
    if script is None:
        return None, 'plugins/session-panel/takeover.py not installed on gateway host'

    cmd = [sys.executable, str(script), 'takeover', '--card-id', card_id, '--repo', str(cand_repo), '--json']
    if wip_branch and str(wip_branch).strip():
        cmd.extend(['--branch', str(wip_branch).strip()])
    proc = _sp.Popen(
        cmd,
        stdin=_sp.DEVNULL,
        stdout=_sp.PIPE,
        stderr=_sp.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except _sp.TimeoutExpired:
        try:
            os.killpg(proc.pid, _sig.SIGKILL)
        except OSError:
            proc.kill()
        proc.communicate()
        return None, f'takeover timed out after {int(timeout_s)}s'
    except Exception as exc:
        try:
            os.killpg(proc.pid, _sig.SIGKILL)
        except OSError:
            pass
        return None, str(exc)

    parsed: dict[str, Any] = {}
    if out and out.strip():
        try:
            obj = json.loads(out.strip().splitlines()[-1])
            if isinstance(obj, dict):
                parsed = obj
        except ValueError:
            parsed = {}
    if proc.returncode == 0:
        wt = parsed.get('worktree_path')
        if isinstance(wt, str) and wt.strip():
            return wt.strip(), None
    err_detail = str(parsed.get('error') or (err or '').strip() or f'exit {proc.returncode}')
    return None, err_detail


def _execute_open_working_session(
    aa: Any,
    card_id: str,
    *,
    repo_hint: Optional[str] = None,
    branch_hint: Optional[str] = None,
    explicit_cwd: Optional[str] = None,
) -> dict[str, Any]:
    takeover_err: Optional[str] = None
    if explicit_cwd:
        eff_cwd: Optional[str] = explicit_cwd
    else:
        eff_cwd, takeover_err = _try_materialize_takeover_worktree(
            card_id,
            repo_path=repo_hint,
            wip_branch=branch_hint,
        )
    try:
        res = aa.open_working_session(
            card_id=card_id,
            cwd=eff_cwd,
            actor='human:desktop',
        )
    except aa.AuroraAsksError as exc:
        code = exc.status if (exc.status is not None and 400 <= exc.status < 500) else 502
        raise HTTPException(code, str(exc)) from exc
    takeover_path = eff_cwd
    if eff_cwd is None and takeover_err is None and isinstance(res, dict):
        repo_url = str(res.get('repo_url') or '').strip()
        res_branch = str(res.get('wip_branch') or branch_hint or '').strip() or None
        if repo_url:
            safe_url = _sanitize_remote_url_for_display(repo_url)
            slug = _repo_slug_from_remote_url(repo_url)
            local_checkout = (Path.home() / 'code' / slug) if slug else None
            if local_checkout is None:
                takeover_err = f'unable to derive checkout name from {safe_url}; opened transcript only'
            elif _checkout_matches_repo_url(local_checkout, repo_url):
                wt_cwd, takeover_err = _try_materialize_takeover_worktree(
                    card_id,
                    repo_path=str(local_checkout),
                    wip_branch=res_branch,
                )
                if wt_cwd:
                    takeover_path = wt_cwd
                    try:
                        res = aa.open_working_session(
                            card_id=card_id,
                            cwd=wt_cwd,
                            actor='human:desktop',
                        )
                        eff_cwd = wt_cwd
                    except aa.AuroraAsksError as exc:
                        takeover_err = str(exc)
            elif not (local_checkout / '.git').exists():
                takeover_err = f'no local checkout at {local_checkout} matching {safe_url}; opened transcript only'
            else:
                takeover_err = f'local checkout {local_checkout} origin does not match {safe_url}; opened transcript only'
        else:
            takeover_err = 'card has no repo_url for local worktree discovery; opened transcript only'
    cwd_bound: bool | None = None
    server_cwd: str | None = None
    if isinstance(res, dict):
        sess_obj = res.get('session')
        if isinstance(sess_obj, dict):
            ident_obj = sess_obj.get('identity')
            raw_scwd = (
                ident_obj.get('cwd')
                if isinstance(ident_obj, dict) and ident_obj.get('cwd')
                else sess_obj.get('cwd')
            )
            if raw_scwd:
                server_cwd = str(raw_scwd).strip() or None
        if 'cwd_bound' in res and res['cwd_bound'] is not None:
            cwd_bound = bool(res['cwd_bound'])
    reported_cwd = eff_cwd if (cwd_bound is True) else server_cwd
    effective_cwd_bound = cwd_bound if (takeover_path or explicit_cwd) else False
    return {
        'ok': True,
        'action': 'open_working_session',
        'card_id': card_id,
        'worker_session_id': res.get('worker_session_id') if isinstance(res, dict) else f'card_sess_{card_id}',
        'cwd': reported_cwd,
        'cwd_bound': effective_cwd_bound,
        'takeover_worktree_path': takeover_path,
        'takeover_error': takeover_err,
        'result': res,
    }


@router.post('/open-working-session')
async def post_open_working_session(body: OpenWorkingSessionBody):
    """Unhide and open a card's durable working session (optionally materializing its local WIP worktree)."""
    aa = _aurora_asks_module()
    card_id = (body.cardId or body.card_id or '').strip()
    if not card_id:
        raise HTTPException(400, 'open-working-session requires cardId')
    repo_hint = body.repoPath or body.repo_path
    branch_hint = body.wipBranch or body.wip_branch
    explicit_cwd = (body.cwd or '').strip() or None

    def _submit():
        return json_safe(
            _execute_open_working_session(
                aa,
                card_id,
                repo_hint=repo_hint,
                branch_hint=branch_hint,
                explicit_cwd=explicit_cwd,
            )
        )

    return await _on_decision(_submit)


@router.post('/card-action')
async def post_card_action(body: CardActionBody):
    """Unified direct human card action (release/retry/archive/undefer/dismiss_outcome/open_working_session) via Aurora CP."""
    aa = _aurora_asks_module()
    card_id = (body.cardId or body.card_id or '').strip()
    act = (body.action or '').strip().lower().replace('-', '_')
    if not card_id:
        raise HTTPException(400, 'card-action requires cardId')
    if act not in ('release', 'retry', 'archive', 'undefer', 'dismiss_outcome', 'open_working_session'):
        raise HTTPException(400, f'Unsupported card action: {body.action}')

    def _submit():
        if act == 'open_working_session':
            payload = _execute_open_working_session(aa, card_id)
            payload['session'] = body.session
            return json_safe(payload)
        try:
            res = aa.submit_card_action(
                card_id=card_id,
                action=act,
                session_id=body.session,
                note=body.note,
                actor='human:desktop',
            )
        except aa.AuroraAsksError as exc:
            raise _cp_http_error(exc) from exc
        return json_safe(res)

    return await _on_decision(_submit)
