# Inbox public item projections and transcript rendering; loaded by store.py.

def _set_title(db, sid: str, title: str) -> None:
    for n in range(1, 50):
        candidate = title if n == 1 else f"{title} ({n})"
        try:
            db.set_session_title(sid, candidate)
            return
        except ValueError:
            continue


def _do_it_line(accept_prompt: str, prompt_label: Optional[str]) -> str:
    """With a short label the full prompt stays out of the card (Do it still sends all of it)."""
    return f"**Do it:** {prompt_label}" if prompt_label else f"**Proposed:** {accept_prompt}"


def _post_text(title: str, body: str, accept_prompt: str, poster: Optional[str],
               prompt_label: Optional[str] = None) -> str:
    parts = [f"**{title}**"]
    if body:
        parts.append(body)
    parts.append(_do_it_line(accept_prompt, prompt_label))
    if prompt_label:
        parts.append(f"_From {poster or 'Hermes'}. Reply to adjust it, or archive to dismiss._")
        return "\n\n".join(parts)
    parts.append(f"_Inbox message{f' from {poster}' if poster else ''}. Press **Do it** to run the "
                 "proposal, reply to adjust it, or archive to dismiss._")
    return "\n\n".join(parts)


def _update_text(body: str, accept_prompt: str, now: float, prompt_label: Optional[str] = None) -> str:
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    parts = [f"**Update {stamp}**"]
    if body:
        parts.append(body)
    parts.append(_do_it_line(accept_prompt, prompt_label))
    return "\n\n".join(parts)


# ── typed cards ─────────────────────────────────────────────────────────────
def item_type(item: dict[str, Any]) -> dict[str, Any]:
    """The card's type snapshot; legacy rows (no snapshot) are the built-in default type."""
    raw = item.get("actions_json")
    if raw:
        try:
            snap = json.loads(raw)
            if isinstance(snap, dict) and isinstance(snap.get("actions"), list):
                return snap
        except ValueError:
            pass
    ct = types_module()
    return ct.snapshot(ct.validate(dict(ct.DEFAULT)))


def item_fields(item: dict[str, Any]) -> dict[str, str]:
    try:
        f = json.loads(item.get("fields_json") or "{}")
        return f if isinstance(f, dict) else {}
    except ValueError:
        return {}


def _item_recommendation(item: dict[str, Any], snap: dict[str, Any], fields: dict[str, str]) -> dict[str, str]:
    actions = snap.get("actions") or []
    rec_act_id = str(fields.get("recommended_action") or snap.get("recommended_action") or "").strip()
    picked: Optional[dict[str, Any]] = None
    if rec_act_id:
        picked = next((a for a in actions if a.get("id") == rec_act_id), None)
    if picked is None:
        picked = next((a for a in actions if a.get("style") == "primary"), None)
    if picked is None and actions:
        picked = actions[0]
    if picked is None:
        picked = {"id": "do_it", "label": "Do it"}

    rec_id = str(picked.get("id") or "do_it").strip() or "do_it"
    rec_label = str(picked.get("label") or rec_id).strip() or "Do it"

    ask_obj: dict[str, Any] = {}
    raw_ask = item.get("ask_json")
    if isinstance(raw_ask, str) and raw_ask.strip():
        try:
            parsed_ask = json.loads(raw_ask)
            if isinstance(parsed_ask, dict):
                ask_obj = parsed_ask
        except ValueError:
            ask_obj = {}
    elif isinstance(item.get("ask"), dict):
        ask_obj = item["ask"]

    explicit_why = str(
        fields.get("recommendation_why")
        or fields.get("recommended_reason")
        or fields.get("why")
        or ask_obj.get("recommendation_reason")
        or ""
    ).strip()
    angle = str(fields.get("option_1_angle") or "").strip()
    grounding = str(fields.get("grounding") or "").strip()
    summary = str(fields.get("summary") or "").strip()
    ask_why_human = str(ask_obj.get("why_human") or "").strip()
    ask_action = str(ask_obj.get("action") or "").strip()

    if explicit_why:
        why = explicit_why[:300]
    elif angle and grounding:
        why = f"{angle} — {grounding}"[:300]
    elif grounding:
        why = grounding[:300]
    elif angle:
        why = f"Recommended angle: {angle}"[:300]
    elif summary:
        why = summary[:300]
    elif ask_why_human:
        why = ask_why_human[:300]
    elif ask_action:
        why = ask_action[:300]
    else:
        tname = str(item.get("type") or snap.get("name") or "default").strip().lower()
        type_label = str(snap.get("label") or tname or "Proposal").strip()
        if tname.startswith(("x-reply", "bsky-reply", "bluesky-reply", "slack-reply")):
            target = str(fields.get("author") or fields.get("channel") or "").strip()
            why = f"Send the drafted reply{f' to {target}' if target else ''} once you confirm tone and accuracy."
        elif tname.startswith(("x-post-thread", "bsky-thread", "bluesky-thread")):
            why = "Publish the drafted thread after reviewing sequence and phrasing."
        elif tname.startswith(("x-", "bsky-", "bluesky-", "social-")):
            slot = str(fields.get("slot") or "").strip()
            why = f"Approve this {type_label} draft{f' ({slot})' if slot else ''} for publication."
        else:
            ap = " ".join(str(item.get("accept_prompt") or "").split())[:200]
            ttl = " ".join(str(item.get("title") or "").split())[:140]
            if ap and tname == "default":
                why = f"Run proposed action: {ap}"
            elif ttl:
                why = f"{rec_label} for {type_label}: {ttl}"
            else:
                why = f"{rec_label} on this {type_label} item."

    return {"id": rec_id, "label": rec_label, "why": why}


def public_item(item: dict[str, Any]) -> dict[str, Any]:
    """REST/tool view: adds ``type``, ``type_label``, ``fields``, ``actions`` (Archive excluded:
    every card has it), ``field_specs``, riff state, and ``recommended``; drops raw json columns."""
    out = {k: v for k, v in item.items() if k not in ("fields_json", "actions_json")}
    snap = item_type(item)
    out["type"] = item.get("type") or "default"
    out["type_label"] = snap.get("label") or out["type"]
    out["fields"] = item_fields(item)
    out["field_specs"] = snap.get("fields") or {}
    out["actions"] = snap["actions"]
    out["riff_count"] = int(item.get("riff_count") or 0)
    out["last_riff_prompt"] = item.get("last_riff_prompt")
    out["last_riff_at"] = item.get("last_riff_at")
    out["recommended"] = _item_recommendation(item, snap, out["fields"])
    return out


def _previews(snap: dict[str, Any], fields: dict[str, str]) -> list[str]:
    out = []
    for name, spec in (snap.get("fields") or {}).items():
        if not spec.get("preview") or name not in fields:
            continue
        val = fields[name]
        quoted = "\n".join("> " + ln if ln else ">" for ln in val.splitlines() or [""])
        mx = spec.get("max")
        count = f"{len(val)}/{mx} chars" if mx else f"{len(val)} chars"
        out.append(f"{quoted}\n\n_{spec.get('label') or name}: {count}_")
    return out


def _actions_line(snap: dict[str, Any], poster: Optional[str]) -> str:
    labels = [f"**{a['label']}**" for a in snap["actions"]] + ["**Archive**"]
    return (f"_{snap.get('label') or snap['name']}{f' from {poster}' if poster else ''}. "
            f"Actions: {', '.join(labels)}._")


def social_thread(fields: dict[str, str]) -> Optional[list]:
    """The card's structured conversation (``thread`` field: JSON list of turns), or None.
    Rendered inline from ``item.fields`` in the Desktop Attention Inbox (``SocialCardView``)."""
    raw = (fields or {}).get("thread")
    if not raw:
        return None
    try:
        turns = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(turns, list) or not turns or not all(
            isinstance(t, dict) and isinstance(t.get("text"), str) for t in turns):
        return None
    return turns


_SOCIAL_CARD_RE = re.compile(
    r"\A(?P<head>.*?)\n\n::social-card(?:\{session=\"[A-Za-z0-9_.:-]+\"\})?\n\n"
    r"<!-- social-card:text\n(?P<plain>.*)\n-->\Z", re.S)


def _unescape_comment_text(text: str) -> str:
    return re.sub(r"< ( *)!--", r"<\1!--", re.sub(r"-- ( *)>", r"--\1>", text))


def plain_message_text(content: Optional[str]) -> str:
    """The plain text of a stored Inbox message: what raw readers (scripts reading ``state.db`` messages, e.g. the
    x-reply watcher's readback) should parse. New social cards emit visible plain markdown directly; historical
    ``::social-card`` messages are unwrapped and their hidden comment unescaped, giving the exact plain text."""
    content = content or ""
    m = _SOCIAL_CARD_RE.match(content)
    if not m:
        return content
    return f"{m['head']}\n\n{_unescape_comment_text(m['plain'])}"


def _typed_post_text(title: str, body: str, poster: Optional[str], snap: dict[str, Any],
                     fields: dict[str, str], sid: Optional[str] = None) -> str:
    del sid
    parts = [f"**{title}**"]
    if body:
        parts.append(body)
    parts += _previews(snap, fields)
    parts.append(_actions_line(snap, poster))
    return "\n\n".join(parts)


def _typed_update_text(body: str, snap: dict[str, Any], fields: dict[str, str], now: float,
                       sid: Optional[str] = None) -> str:
    del sid
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    parts = [f"**Update {stamp}**"]
    if body:
        parts.append(body)
    parts += _previews(snap, fields)
    return "\n\n".join(parts)
