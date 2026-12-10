# Aurora Kanban task routing for Inbox; loaded into the store.py facade namespace.

def _aurora_card_human_request(task_id: str) -> Optional[dict[str, Any]]:
    """Fetch the structured ``human_request`` dict of an Aurora card via CP HTTP, or None."""
    try:
        cli = _aurora_client()
    except Exception:
        return None
    if cli is None or not hasattr(cli, "get_card"):
        return None
    try:
        resp = cli.get_card(str(task_id)) or {}
    except Exception:
        return None
    card = resp.get("card") if isinstance(resp.get("card"), dict) else resp
    if not isinstance(card, dict):
        return None
    hr = card.get("human_request")
    if isinstance(hr, str) and hr.strip():
        try:
            hr = json.loads(hr)
        except ValueError:
            return None
    return hr if isinstance(hr, dict) else None


def _aurora_guard() -> Optional[dict[str, Any]]:
    if not (Path(__file__).resolve().parents[1] / "aurora_cp.py").is_file():
        return None
    try:
        return _aurora_cp()
    except (ImportError, OSError):
        return None


def _aurora_kanban_selected() -> bool:
    """True when Aurora Kanban was explicitly enabled via env or ``<home>/aurora-cp.env`` / ``.env``."""
    guard = _aurora_guard()
    truthy = guard["TRUTHY"] if guard is not None else frozenset({"1", "true", "yes", "on"})
    falsy = guard["FALSY"] if guard is not None else frozenset({"0", "false", "no", "off"})
    explicit = (os.environ.get("HERMES_AURORA_KANBAN") or "").strip().lower()
    if explicit:
        return explicit in truthy
    primary = (os.environ.get("HERMES_AURORA_PRIMARY") or "").strip().lower()
    if primary in truthy:
        return True
    if guard is None:
        return False
    if guard["pytest_live_aurora_blocked"]() and not (os.environ.get("HERMES_HOME") or "").strip():
        return False
    home = _home()
    dirs = [home]
    if home.parent.name == "profiles":
        dirs.append(home.parent.parent)
    cp_env: dict[str, str] = {}
    merged_env: dict[str, str] = {}
    for d in reversed(dirs):
        cp_env.update(guard["read_root_env"](d, include_dot_env=False))
        merged_env.update(guard["read_root_env"](d))
    raw_kanban = (merged_env.get("HERMES_AURORA_KANBAN") or "").strip().lower()
    if raw_kanban:
        return raw_kanban in truthy
    if primary in falsy:
        return False
    raw_primary = (merged_env.get("HERMES_AURORA_PRIMARY") or "").strip().lower()
    if raw_primary in truthy:
        return True
    return any((cp_env.get(k) or "").strip() for k in guard["TOKEN_KEYS"])


class _AuroraCPCardClient:
    """Aurora Control Plane card client backed by shared ``plugins/aurora_cp.py``."""

    def __init__(self, cp: dict[str, Any], base_url: str, token: str) -> None:
        self._cp = cp
        self.base_url = base_url
        self.token = token

    def create_card(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._cp["create_card"](self.base_url, self.token, payload)

    def add_comment(self, card_id: str, body: str, *, author: str = "inbox") -> dict[str, Any]:
        return self._cp["add_card_comment"](self.base_url, self.token, card_id, body, author=author)

    def get_card(self, card_id: str) -> dict[str, Any]:
        return self._cp["get_card"](self.base_url, self.token, card_id)


def _aurora_client():
    """Aurora Control Plane card client when Aurora Kanban is active here, else None."""
    if not _aurora_kanban_selected():
        return None
    cp = _aurora_guard()
    if cp is None:
        raise TaskError("Aurora Kanban is enabled, but plugins/aurora_cp.py is unavailable")
    try:
        home = _home()
        cfg = cp["config"](
            home,
            enable_keys=("HERMES_AURORA_KANBAN", "HERMES_AURORA_PRIMARY", *cp["DEFAULT_ENABLE_KEYS"]),
            require_token=False,
        )
        base_url = cfg[0].rstrip("/") if cfg is not None else ""
        token = cfg[1] if cfg is not None else ""
        if cfg is None or not token or base_url == cp["DEFAULT_CP_URL"]:
            # Profile homes may inherit CP URL/token from the root Hermes home (home.parent.parent).
            root_env: dict[str, str] = {}
            dirs = [home, *([home.parent.parent] if home.parent.name == "profiles" else [])]
            for d in reversed(dirs):
                root_env.update(cp["read_root_env"](d))
            merged = {**root_env, **os.environ}
            env_url = next((str(merged.get(k) or "").strip() for k in cp["URL_KEYS"] if str(merged.get(k) or "").strip()), "")
            if not base_url or (base_url == cp["DEFAULT_CP_URL"] and env_url):
                base_url = (env_url or cp["DEFAULT_CP_URL"]).rstrip("/")
            if not token:
                token = next((str(merged.get(k) or "").strip() for k in cp["TOKEN_KEYS"] if str(merged.get(k) or "").strip()), "")
        if not token:
            raise ValueError("Aurora CP token is required")
        return _AuroraCPCardClient(cp, base_url, token)
    except Exception as exc:
        raise TaskError(f"Aurora Kanban client setup failed: {exc}") from exc


def _aurora_create(cli, *, title, body, assignee, board, skills, key):
    payload = {"title": title.strip(), "body": body or "", "lane": board or "default", "status": "ready",
               "priority": 0, "created_by": "inbox", "human_approved": True, "assignee": assignee,
               "required_capabilities": [], "skills": list(skills or []), "workspace_kind": "scratch",
               "owning_session_id": None, "depends_on": [], "idempotency_key": key, "metadata": {"aurora_native": True}}
    try:
        res = cli.create_card(payload) or {}
    except Exception as exc:
        raise TaskError(f"Aurora card create failed: {exc}") from exc
    card = res.get("card") or {}
    if not card.get("id"):
        raise TaskError(f"Aurora card create returned no card: {res!r}")
    return res.get("created") is not False, card


def _aurora_task_creator(cli, *, title, body, assignee, board, skills, idempotency_key) -> str:
    """``kanban_task_creator`` on Aurora: create/comment through the control plane, never SQLite, and no
    SQLite fallback when it fails (the inbox card stays open and the drain retries). The CP returns the existing
    card for a repeated ``idempotency_key`` whatever its status and keys are immutable, so a refusal recurring
    after its card finished files under ``<key>#after:<finished id>`` (the legacy chain), walked from the base."""
    kw = dict(assignee=assignee, board=board, skills=skills)
    chained = bool(idempotency_key) and idempotency_key.startswith(("inbox-refused:", "inbox-junk:"))
    created, card = _aurora_create(cli, title=title, body=body, key=idempotency_key, **kw)
    if created or not chained:
        return card["id"]
    for _ in range(20):
        if card.get("status") not in _AURORA_DONE:
            # Repeats of one refusal collect on one card.
            try:
                cli.add_comment(card["id"], body, author="inbox")
            except Exception as exc:
                raise TaskError(f"Aurora comment on {card['id']} failed: {exc}") from exc
            return card["id"]
        old = card["id"]
        created, card = _aurora_create(
            cli, title=title, key=f"{idempotency_key}{_AURORA_AFTER}{old}",
            body=f"The earlier card {old} is done, yet this refusal recurred.\n\n{body}", **kw)
        if created:
            try:
                cli.add_comment(old, f"Refused again after this card was done; follow-up: {card['id']}",
                                author="inbox")
            except Exception as exc:
                raise TaskError(f"Aurora comment on {old} failed: {exc}") from exc
            return card["id"]
    raise TaskError(f"refusal {idempotency_key!r} has more than 20 finished cards in its chain")


def kanban_task_creator(*, title: str, body: str, assignee: str, board=None, skills=None,
                        idempotency_key=None) -> str:
    """Create or comment on a card through the selected control plane only."""
    cli = _aurora_client()
    if cli is None:
        raise TaskError("Aurora Kanban must be selected for Inbox card creation")
    return _aurora_task_creator(cli, title=title, body=body, assignee=assignee, board=board, skills=skills,
                                idempotency_key=idempotency_key)

