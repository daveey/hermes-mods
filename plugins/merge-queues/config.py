"""Merge-queue monitor configuration.

Read from ``$HERMES_MERGE_QUEUES_CONFIG`` or ``<hermes home>/merge-queues.yaml``. Nothing about the
monitored repositories lives in this (public) code: every repo, branch and mode comes from that file.

```yaml
repos:
  - repo: owner/name            # required
    branch: main                # default main
    mode: auto                  # auto | native_mq | merge_train | pr_queue
    train_branch_prefix: mq/train-
    main_health_workflow: main-health.yml   # optional workflow file name
    local_train_dir: /path/to/trains        # optional, read-only JSON files
    train_comment_marker: queue-status     # optional: paired with train_bot_login
    train_bot_login: queue-bot[bot]
    pr_queue_max_age_hours: 48  # pr_queue: non-auto-merge PRs older than this are not "queued"
    required_contexts:          # optional (pr_queue/auto): status/check names required before MERGEABLE
      - antigravity/reviewed-merge
poll_interval_active_s: 45
poll_interval_idle_s: 90
warn_wait_minutes: 30
crit_wait_minutes: 60
discover_from_runners: false    # also monitor repository scopes named in runners.yaml (mode auto)
```

Fallback when the file is absent: a ``merge_queues:`` mapping with the same keys in ``config.yaml``.
No file and no mapping = unconfigured: the plugin never polls.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

MODES = ('auto', 'native_mq', 'merge_train', 'pr_queue')
REPO_RE = re.compile(r'^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$')
BRANCH_RE = re.compile(r'^[A-Za-z0-9._/-]{1,200}$')
WORKFLOW_RE = re.compile(r'^[A-Za-z0-9._-]{1,200}\.ya?ml$')
MAX_REPOS = 20


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class RepoConfig:
    repo: str
    branch: str = 'main'
    mode: str = 'auto'
    train_branch_prefix: str = 'mq/train-'
    main_health_workflow: Optional[str] = None
    local_train_dir: Optional[str] = None
    pr_queue_max_age_hours: float = 48.0
    train_comment_marker: Optional[str] = None
    train_bot_login: Optional[str] = None
    required_contexts: Tuple[str, ...] = ()

    @property
    def owner(self) -> str:
        return self.repo.split('/', 1)[0]

    @property
    def name(self) -> str:
        return self.repo.split('/', 1)[1]


@dataclass(frozen=True)
class Config:
    repos: List[RepoConfig] = field(default_factory=list)
    poll_interval_active_s: int = 45
    poll_interval_idle_s: int = 90
    warn_wait_minutes: int = 30
    crit_wait_minutes: int = 60
    source: str = ''

    @property
    def configured(self) -> bool:
        return bool(self.repos)


def hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:  # noqa: BLE001 -- outside a Hermes process (tests, CLI)
        return Path(os.environ.get('HERMES_HOME') or Path.home() / '.hermes')


def config_path(home: Optional[Path] = None) -> Path:
    override = os.environ.get('HERMES_MERGE_QUEUES_CONFIG')
    if override:
        return Path(override).expanduser()
    return Path(home or hermes_home()) / 'merge-queues.yaml'


def _int(raw, key, default, lo, hi):
    v = raw.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise ConfigError(f'{key} must be a number in [{lo}, {hi}]')
    return int(v)


def _repo(entry) -> RepoConfig:
    if isinstance(entry, str):
        entry = {'repo': entry}
    if not isinstance(entry, dict):
        raise ConfigError('each repos entry must be a mapping or "owner/name"')
    repo = str(entry.get('repo') or '').strip()
    if not REPO_RE.match(repo):
        raise ConfigError(f'invalid repo {repo!r} (want owner/name)')
    branch = str(entry.get('branch') or 'main').strip()
    if not BRANCH_RE.match(branch) or '..' in branch:
        raise ConfigError(f'invalid branch for {repo}')
    mode = str(entry.get('mode') or 'auto').strip()
    if mode not in MODES:
        raise ConfigError(f'invalid mode {mode!r} for {repo} (want one of {", ".join(MODES)})')
    prefix = str(entry.get('train_branch_prefix') or 'mq/train-').strip()
    if not BRANCH_RE.match(prefix):
        raise ConfigError(f'invalid train_branch_prefix for {repo}')
    wf = entry.get('main_health_workflow')
    if wf is not None:
        wf = str(wf).strip()
        if not WORKFLOW_RE.match(wf):
            raise ConfigError(f'invalid main_health_workflow for {repo} (want a workflow file name)')
    train_dir = entry.get('local_train_dir')
    if train_dir is not None:
        train_dir = str(Path(str(train_dir)).expanduser())
    age = entry.get('pr_queue_max_age_hours', 48)
    if isinstance(age, bool) or not isinstance(age, (int, float)) or not 0 < age <= 24 * 90:
        raise ConfigError(f'invalid pr_queue_max_age_hours for {repo}')
    marker, bot = entry.get('train_comment_marker'), entry.get('train_bot_login')
    if bool(marker) != bool(bot):
        raise ConfigError('train_comment_marker and train_bot_login must be configured together')
    if marker is not None and (not isinstance(marker, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', marker)):
        raise ConfigError('invalid train_comment_marker')
    if bot is not None and (not isinstance(bot, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}(?:\[bot\])?', bot)):
        raise ConfigError('invalid train_bot_login')
    raw_req = entry.get('required_contexts') or []
    if not isinstance(raw_req, list) or len(raw_req) > 20 or any(
            not isinstance(x, str) or not x.strip() or len(x.strip()) > 200 for x in raw_req):
        raise ConfigError(f'invalid required_contexts for {repo}')
    req_ctx = tuple(dict.fromkeys(x.strip() for x in raw_req))
    if req_ctx and mode == 'native_mq':
        raise ConfigError(f'required_contexts is not supported with mode=native_mq for {repo}')
    return RepoConfig(repo=repo, branch=branch, mode=mode, train_branch_prefix=prefix,
                      train_comment_marker=marker, train_bot_login=bot,
                      main_health_workflow=wf or None, local_train_dir=train_dir,
                      pr_queue_max_age_hours=float(age), required_contexts=req_ctx)


def _load_yaml(text: str):
    """Parse YAML with PyYAML when available, else ruamel.yaml (which upstream Hermes ships)."""
    try:
        import yaml
    except ImportError:
        yaml = None
    if yaml is not None:
        try:
            return yaml.safe_load(text) or {}
        except yaml.YAMLError as e:
            raise ConfigError(f'invalid YAML: {e}') from e
    try:
        from ruamel.yaml import YAML
        from ruamel.yaml.error import YAMLError as RuamelYAMLError
    except ImportError as e:
        raise ConfigError('PyYAML or ruamel.yaml is required to read YAML config') from e
    try:
        return YAML(typ='safe', pure=True).load(text) or {}
    except RuamelYAMLError as e:
        raise ConfigError(f'invalid YAML: {e}') from e


def _runner_repos(home: Path) -> List[str]:
    """Repository scopes named in runners.yaml (``kind: repository``, ``name: owner/repo``)."""
    try:
        doc = _load_yaml((home / 'runners.yaml').read_text())
    except Exception:  # noqa: BLE001 -- absent or unreadable: nothing discovered
        return []
    found = []

    def walk(v):
        if isinstance(v, dict):
            if v.get('kind') == 'repository' and isinstance(v.get('name'), str):
                name = v['name'].strip()
                if REPO_RE.match(name) and not name.endswith('/.github'):
                    found.append(name)
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(doc)
    return list(dict.fromkeys(found))


def normalize(raw, *, home: Optional[Path] = None, source: str = '') -> Config:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError('merge-queues config must be a mapping')
    entries = raw.get('repos') or []
    if not isinstance(entries, list):
        raise ConfigError('repos must be a list')
    repos = [_repo(e) for e in entries]
    if raw.get('discover_from_runners') and home is not None:
        known = {r.repo.lower() for r in repos}
        for name in _runner_repos(home):
            if name.lower() not in known:
                repos.append(RepoConfig(repo=name))
                known.add(name.lower())
    seen = set()
    for r in repos:
        key = (r.repo.lower(), r.branch)
        if key in seen:
            raise ConfigError(f'duplicate repo {r.repo}@{r.branch}')
        seen.add(key)
    if len(repos) > MAX_REPOS:
        raise ConfigError(f'at most {MAX_REPOS} repos')
    warn = _int(raw, 'warn_wait_minutes', 30, 1, 24 * 60)
    crit = _int(raw, 'crit_wait_minutes', 60, 1, 7 * 24 * 60)
    if crit < warn:
        raise ConfigError('crit_wait_minutes must be >= warn_wait_minutes')
    return Config(repos=repos,
                  poll_interval_active_s=_int(raw, 'poll_interval_active_s', 45, 15, 3600),
                  poll_interval_idle_s=_int(raw, 'poll_interval_idle_s', 90, 15, 3600),
                  warn_wait_minutes=warn, crit_wait_minutes=crit, source=source)


def load(home: Optional[Path] = None) -> Config:
    """The configuration, or an unconfigured ``Config`` when neither source exists. Raises ConfigError on bad input."""
    home = Path(home or hermes_home())
    path = config_path(home)
    if path.is_file():
        try:
            raw = _load_yaml(path.read_text())
        except ConfigError as e:
            raise ConfigError(f'{path.name}: invalid YAML') from e
        return normalize(raw, home=home, source=str(path))
    main = home / 'config.yaml'
    if main.is_file():
        try:
            doc = _load_yaml(main.read_text())
        except ConfigError:
            doc = {}
        section = doc.get('merge_queues') if isinstance(doc, dict) else None
        if isinstance(section, dict):
            return normalize(section, home=home, source=f'{main}#merge_queues')
    return Config(source='')


def signature(home: Optional[Path] = None):
    """Cheap change key for the config sources (path, mtime, size)."""
    home = Path(home or hermes_home())
    out = []
    for p in (config_path(home), home / 'config.yaml', home / 'runners.yaml'):
        try:
            st = p.stat()
            out.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((str(p), None, None))
    return tuple(out)
