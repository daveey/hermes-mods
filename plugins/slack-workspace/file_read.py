"""File reads for slack-workspace: authorization is derived from the file's own Slack share list."""
from __future__ import annotations

import json
import re
from typing import Any, Optional

# ---- file reads: scoped by the file's authoritative share list ------------------------------------

FILE_READ_MAX_BYTES = 5 * 1024 * 1024
FILE_READ_DEFAULT_LIMIT = 400
FILE_READ_MAX_LIMIT = 2000
_FILE_ENVELOPE_CHARS = 1800  # reserved for the JSON wrapper around ``content``
_TEXT_MIMES = {"application/json", "application/xml", "application/x-yaml", "application/yaml",
               "application/javascript", "application/x-sh", "application/csv", "application/x-subrip"}
_TEXT_FILETYPES = {"text", "markdown", "md", "csv", "tsv", "json", "xml", "yaml", "vtt", "srt", "txt",
                   "javascript", "python", "shell", "sql", "html", "css", "log", "diff", "post", "space",
                   "quip", "canvas", "c", "cpp", "java", "go", "rust", "ruby", "php", "swift", "kotlin",
                   "typescript", "latex", "ini", "toml"}
_HTML_FILETYPES = {"html", "post", "space", "quip", "canvas"}


def _file_id(ref: Any) -> str:
    ref = str(ref or "").strip().strip("<>").split("|")[0].strip()
    if re.fullmatch(r"F[A-Z0-9]{6,}", ref):
        return ref
    m = re.search(r"/files/(?:[^/?#]+/)?(F[A-Z0-9]{6,})(?:[/?#]|$)", ref)
    return m.group(1) if m else ""


def _file_share_ids(f: dict) -> list[str]:
    """Conversations the file is shared into, from Slack's own response (never caller params)."""
    out: list[str] = []
    for key in ("channels", "groups", "ims"):
        for cid in f.get(key) or []:
            if isinstance(cid, str):
                out.append(cid)
    shares = f.get("shares") or {}
    if isinstance(shares, dict):
        for kind in ("public", "private"):
            block = shares.get(kind) or {}
            if isinstance(block, dict):
                out.extend(k for k in block if isinstance(k, str))
    return sorted({c for c in out if re.fullmatch(r"[CGD][A-Z0-9]+", c)})


def _file_authorized_channels(state, who: dict, share_ids: list[str]) -> list[str]:
    cur = who.get("channel") or ""
    if who.get("external"):
        return [c for c in share_ids if cur and c == cur]
    if who.get("trusted"):
        return list(share_ids)
    ok = []
    for cid in share_ids:
        if cid == cur:
            ok.append(cid)
            continue
        if not state.can_read(cid, who)[0]:
            continue
        info = state.channel_info(cid)
        if info.get("ext_shared") or info.get("private") or info.get("unknown"):
            continue
        ok.append(cid)
    return ok


def _file_fetch_authorized(state, who: dict, ref: Any, core) -> tuple[Optional[dict], list[str], Optional[str]]:
    """Return (file, authorized_channel_ids, error). On any denial nothing about the file is returned."""
    fid = _file_id(ref)
    if not fid:
        return None, [], "file must be a Slack file id (F…) or a Slack file permalink"
    try:
        f = state.api("files.info", {"file": fid}).get("file")
    except core.SlackError as exc:
        hint = " (the Slack app needs the files:read scope; ask an admin to add it and reinstall)" \
            if exc.error == "missing_scope" else ""
        return None, [], f"could not read that file: {exc.error}{hint}"
    except Exception:
        return None, [], "could not read that file"
    denied = "that file is not shared in a conversation you may read from here"
    if not isinstance(f, dict) or f.get("mode") in ("tombstone", "hidden_by_limit"):
        return None, [], denied
    shared = _file_share_ids(f)
    if not shared and not who.get("trusted"):
        return None, [], denied
    allowed = _file_authorized_channels(state, who, shared)
    if not allowed and not who.get("trusted"):
        return None, [], denied
    return f, allowed, None


def _is_text_file(f: dict) -> bool:
    mime = (f.get("mimetype") or "").lower().split(";")[0].strip()
    ft = (f.get("filetype") or "").lower()
    return (mime.startswith("text/") or mime in _TEXT_MIMES or mime.endswith("+json") or mime.endswith("+xml")
            or ft in _TEXT_FILETYPES)


def _json_len(s: str) -> int:
    return len(json.dumps(s, ensure_ascii=False))


def _page_lines(lines: list[str], offset: int, limit: int, budget: int) -> tuple[str, Optional[int], bool]:
    """Take up to ``limit`` lines from 1-based ``offset`` so the JSON-encoded text stays within ``budget``."""
    out, used, i, clipped = [], 0, offset - 1, False
    while i < len(lines) and len(out) < limit:
        cost = _json_len(lines[i])  # 2 quote chars + a 2-char escaped newline cancel out
        if used + cost > budget:
            if not out:  # one enormous line: hard-truncate it, move on
                keep = lines[i]
                while keep and used + _json_len(keep) > budget:
                    keep = keep[: max(0, int(len(keep) * 0.8) - 1)]
                out.append(keep)
                clipped = True
                i += 1
            break
        out.append(lines[i])
        used += cost
        i += 1
    return "\n".join(out), (i + 1 if i < len(lines) else None), clipped


def tool_file_read(state, args: dict, *, core, out, max_chars: int) -> str:
    _out = out
    who = state.requester()
    # A caller-supplied ``channel`` is deliberately ignored: authorization comes from the share list.
    f, allowed, err = _file_fetch_authorized(state, who, args.get("file"), core)
    if err or f is None:
        return _out({"error": err})
    try:
        offset = max(1, int(args.get("offset") or 1))
        limit = min(FILE_READ_MAX_LIMIT, max(1, int(args.get("limit") or FILE_READ_DEFAULT_LIMIT)))
    except (TypeError, ValueError):
        return _out({"error": "offset and limit must be integers"})
    shared_in = []
    for cid in allowed[:10]:
        nm = state.channel_info(cid).get("name") or cid
        shared_in.append(nm if nm.startswith("dm:") else "#" + nm)
    meta = {"file": f.get("id"), "name": str(f.get("name") or "")[:200], "title": str(f.get("title") or "")[:200],
            "filetype": f.get("filetype"), "mimetype": f.get("mimetype"), "size": f.get("size"),
            "shared_in": shared_in}
    if not _is_text_file(f):
        return _out({**meta, "note": "binary or non-text file: metadata only, content is not returned"})
    url = f.get("url_private_download") or f.get("url_private") or ""
    size = f.get("size")
    if isinstance(size, int) and size > FILE_READ_MAX_BYTES:
        return _out({**meta, "error": f"file is larger than {FILE_READ_MAX_BYTES // (1024 * 1024)} MB; not downloaded"})
    try:
        body, ctype = state.download(url, FILE_READ_MAX_BYTES)
    except core.SlackError as exc:
        hint = " (the Slack app likely needs the files:read scope)" if exc.error.startswith("http_40") else ""
        return _out({**meta, "error": f"download failed: {exc.error}{hint}"})
    except Exception as exc:
        return _out({**meta, "error": f"download failed: {type(exc).__name__}"})
    if ctype.lower().startswith("text/html") and (f.get("filetype") or "").lower() not in _HTML_FILETYPES:
        return _out({**meta, "error": "Slack returned a login page instead of the file "
                                      "(the app is missing the files:read scope; an admin must add it and reinstall)"})
    text = body.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total = len(lines)
    page, nxt, clipped = _page_lines(lines, offset, limit, max_chars - _FILE_ENVELOPE_CHARS)
    out = {**meta, "total_lines": total, "offset": offset, "limit": limit, "next_offset": nxt}
    if clipped:
        out["note"] = "one very long line was truncated"
    out["content"] = page
    return _out(out)


def api_file_info(state, who: dict, params: dict, *, core, out) -> str:
    _out = out
    extra = set(params) - {"file"}
    if extra or not params.get("file"):
        return _out({"error": "files.info takes exactly one `file` id; its audience is checked from the file's share list"})
    f, _allowed, err = _file_fetch_authorized(state, who, params.get("file"), core)
    if err or f is None:
        return _out({"error": err})
    return _out({"tier": core.READ, "ok": True, "file": f})

