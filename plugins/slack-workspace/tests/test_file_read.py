"""slack_file_read / files.info: authorization comes from the file's own share list. Fakes only."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("file_read_sw", HERE / "__init__.py",
                                             submodule_search_locations=[str(HERE)])
sw = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sw
spec.loader.exec_module(sw)

CHANNELS = {
    "C1": {"id": "C1", "name": "cur", "is_private": False},
    "C2": {"id": "C2", "name": "other-public", "is_private": False},
    "C3": {"id": "C3", "name": "ext", "is_private": False, "is_ext_shared": True},
    "G9": {"id": "G9", "name": "secret", "is_private": True},
    "D5": {"id": "D5", "is_im": True, "user": "U5"},
    "G8": {"id": "G8", "name": "mpdm-a--b", "is_mpim": True, "is_private": True},
}
SECRET = "TOP-SECRET-FILE-NAME"


def finfo(**kw):
    f = {"id": "F0TESTFILE1", "name": SECRET + ".md", "title": SECRET, "filetype": "markdown",
         "mimetype": "text/markdown", "size": 100, "url_private_download": "https://files.slack.com/files-pri/T-F1/x.md",
         "channels": [], "groups": [], "ims": []}
    f.update(kw)
    return f


class Env:
    def __init__(self, st, file_obj, body=b""):
        self.api_calls, self.downloads = [], []
        self.file_obj, self.body = file_obj, body

        def api(method, params=None):
            self.api_calls.append((method, params))
            if method == "files.info":
                if isinstance(self.file_obj, Exception):
                    raise self.file_obj
                return {"ok": True, "file": self.file_obj}
            if method == "conversations.info":
                cid = params["channel"]
                if cid not in CHANNELS:
                    raise sw.core.SlackError(method, "channel_not_found")
                return {"ok": True, "channel": CHANNELS[cid]}
            raise AssertionError(method)

        def download(url, max_bytes):
            self.downloads.append(url)
            return self.body, "text/markdown"

        st.api, st.download = api, download


@pytest.fixture
def state(tmp_path):
    st = sw.State(tmp_path)
    st.requester = lambda: {"trusted": False, "external": False, "channel": "C1", "user": "U1"}
    return st


def read(state, **args):
    return json.loads(sw.tool_file_read(state, {"file": "F0TESTFILE1", **args}))


def test_current_channel_paginates(state):
    lines = [f"line {i} " + "x" * 200 for i in range(1, 301)]
    env = Env(state, finfo(channels=["C1"]), "\n".join(lines).encode())
    seen, off, pages = [], 1, 0
    while off:
        raw = sw.tool_file_read(state, {"file": "F0TESTFILE1", "offset": off, "limit": 400})
        assert len(raw) < 14000
        out = json.loads(raw)
        assert out["offset"] == off and out["total_lines"] == 300
        seen += out["content"].split("\n")
        off = out["next_offset"]
        pages += 1
    assert pages > 1 and seen == lines
    assert out["shared_in"] == ["#cur"]
    assert len(env.downloads) == pages


def test_limit_and_offset(state):
    Env(state, finfo(channels=["C1"]), b"a\nb\nc\nd\n")
    out = read(state, offset=2, limit=2)
    assert out["content"] == "b\nc" and out["next_offset"] == 4
    out = read(state, offset=4, limit=2)
    assert out["content"] == "d" and out["next_offset"] is None


def test_permalink_is_parsed(state):
    env = Env(state, finfo(channels=["C1"]), b"hi")
    url = "https://ws.slack.com/files/U1/F0TESTFILE1/2026-12-17_x.md"
    out = json.loads(sw.tool_file_read(state, {"file": url}))
    assert out["content"] == "hi"
    assert env.api_calls[0] == ("files.info", {"file": "F0TESTFILE1"})


def test_public_internal_other_channel_allowed(state):
    Env(state, finfo(channels=["C2"]), b"hello")
    out = read(state)
    assert out["content"] == "hello" and out["shared_in"] == ["#other-public"]


def test_share_via_shares_dict(state):
    Env(state, finfo(shares={"public": {"C2": [{"ts": "1.0"}]}}), b"hello")
    assert read(state)["content"] == "hello"


@pytest.mark.parametrize("field,cid", [("groups", "G9"), ("ims", "D5"), ("groups", "G8")])
def test_private_shares_refused_without_leak(state, field, cid):
    env = Env(state, finfo(**{field: [cid]}), b"secret body")
    raw = sw.tool_file_read(state, {"file": "F0TESTFILE1"})
    assert "error" in json.loads(raw)
    assert SECRET not in raw and "secret body" not in raw
    assert env.downloads == []


def test_private_shares_dict_refused(state):
    env = Env(state, finfo(shares={"private": {"G9": [{"ts": "1.0"}]}}), b"secret body")
    raw = sw.tool_file_read(state, {"file": "F0TESTFILE1"})
    assert "error" in json.loads(raw) and SECRET not in raw and env.downloads == []


def test_current_private_channel_allowed(state):
    state.requester = lambda: {"trusted": False, "external": False, "channel": "G9", "user": "U1"}
    Env(state, finfo(groups=["G9"]), b"ok")
    assert read(state)["content"] == "ok"


def test_ext_shared_channel_not_readable_from_elsewhere(state):
    env = Env(state, finfo(channels=["C3"]), b"x")
    raw = sw.tool_file_read(state, {"file": "F0TESTFILE1"})
    assert "error" in json.loads(raw) and SECRET not in raw and env.downloads == []


def test_mixed_shares_allow_if_any_authorized(state):
    Env(state, finfo(channels=["C2"], groups=["G9"]), b"ok")
    out = read(state)
    assert out["content"] == "ok" and out["shared_in"] == ["#other-public"]  # private channel not named


def test_external_turn_only_current_channel(state):
    state.requester = lambda: {"trusted": False, "external": True, "channel": "C3", "user": "U1"}
    env = Env(state, finfo(channels=["C2"]), b"x")
    raw = sw.tool_file_read(state, {"file": "F0TESTFILE1"})
    assert "error" in json.loads(raw) and SECRET not in raw and env.downloads == []
    Env(state, finfo(channels=["C2", "C3"]), b"yes")
    assert read(state)["content"] == "yes"


def test_channel_param_does_not_influence_auth(state):
    env = Env(state, finfo(groups=["G9"]), b"x")
    for hint in ("G9", "C1", "#cur"):
        raw = sw.tool_file_read(state, {"file": "F0TESTFILE1", "channel": hint})
        assert "error" in json.loads(raw) and SECRET not in raw
    assert env.downloads == []


def test_empty_share_list_refused(state):
    env = Env(state, finfo(), b"x")
    raw = sw.tool_file_read(state, {"file": "F0TESTFILE1"})
    assert "error" in json.loads(raw) and SECRET not in raw and env.downloads == []


def test_files_info_failure_refused(state):
    env = Env(state, sw.core.SlackError("files.info", "file_not_found"))
    out = read(state)
    assert "error" in out and env.downloads == []


def test_missing_scope_hint(state):
    Env(state, sw.core.SlackError("files.info", "missing_scope", {"needed": "files:read"}))
    assert "files:read" in read(state)["error"]


def test_tombstone_refused(state):
    env = Env(state, finfo(channels=["C1"], mode="tombstone"), b"x")
    assert "error" in read(state) and env.downloads == []


def test_binary_is_metadata_only(state):
    env = Env(state, finfo(channels=["C1"], mimetype="image/png", filetype="png"), b"\x89PNG")
    out = read(state)
    assert "content" not in out and out["name"].startswith(SECRET) and env.downloads == []


def test_oversize_not_downloaded(state):
    env = Env(state, finfo(channels=["C1"], size=sw.FILE_READ_MAX_BYTES + 1), b"x")
    assert "error" in read(state) and env.downloads == []


def test_login_page_reports_scope(state):
    env = Env(state, finfo(channels=["C1"]), b"<html>login</html>")
    state.download = lambda url, n: (b"<html>login</html>", "text/html; charset=utf-8")
    assert "files:read" in read(state)["error"]
    assert env.api_calls


def test_long_single_line_stays_bounded(state):
    Env(state, finfo(channels=["C1"]), ("y" * 50000 + "\nnext").encode())
    raw = sw.tool_file_read(state, {"file": "F0TESTFILE1"})
    out = json.loads(raw)
    assert len(raw) < 14000 and out["next_offset"] == 2


def test_trusted_reads_any_file(state):
    state.requester = lambda: {"trusted": True, "external": False, "channel": "D1", "user": "adm"}
    Env(state, finfo(groups=["G9"]), b"admin ok")
    assert read(state)["content"] == "admin ok"


def test_bad_file_ref(state):
    env = Env(state, finfo(channels=["C1"]))
    out = json.loads(sw.tool_file_read(state, {"file": "not a file"}))
    assert "error" in out and env.api_calls == []


# ---- slack_api files.info goes through the same check -------------------------------------------

def test_api_files_info_allowed_when_shared(state):
    Env(state, finfo(channels=["C2"]))
    out = json.loads(sw.tool_api(state, {"method": "files.info", "params": {"file": "F0TESTFILE1"}}))
    assert out["ok"] and out["file"]["id"] == "F0TESTFILE1"


def test_api_files_info_denied_before_leak(state):
    env = Env(state, finfo(groups=["G9"]))
    raw = sw.tool_api(state, {"method": "files.info", "params": {"file": "F0TESTFILE1", "channel": "C1"}})
    assert "error" in json.loads(raw) and SECRET not in raw
    raw = sw.tool_api(state, {"method": "files.info", "params": {"file": "F0TESTFILE1"}})
    assert "error" in json.loads(raw) and SECRET not in raw and env.downloads == []


@pytest.mark.parametrize("method", ["files.list", "search.files", "search.messages", "search.all"])
def test_other_unscoped_reads_still_refused(state, method):
    env = Env(state, finfo(channels=["C1"]))
    assert "error" in json.loads(sw.tool_api(state, {"method": method, "params": {"channel": "C1"}}))
    assert env.api_calls == []


def test_download_refuses_non_slack_host():
    with pytest.raises(sw.core.SlackError):
        sw.core.download("xoxb-x", "https://evil.example.com/f", 10)
    assert not sw.core.slack_file_url_ok("http://files.slack.com/x")
    assert sw.core.slack_file_url_ok("https://files.slack.com/x")


def test_record_event_keeps_file_id(state):
    state.store.record_event({"type": "message", "channel": "C1", "ts": "1.0", "user": "U1", "text": "see",
                             "files": [{"id": "F9", "name": "t.md"}]})
    assert "[file: t.md (F9)]" in state.store.recent("C1", 0)[0]["text"]
