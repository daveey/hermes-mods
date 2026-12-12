#!/usr/bin/env bash
# Install every mod in this repo into a Hermes home (default ~/.hermes).
#
#   ./install.sh                 link + enable all plugins, desktop plugins and skills
#   ./install.sh --community     ...and install the pinned community plugins in hermes-pack.yaml
#   ./install.sh --extras        ...and the optional ones in hermes-pack-extras.yaml (Home Assistant, Spotify)
#   ./install.sh --copy          copy instead of symlink (freeze this version; `git pull` won't update it)
#   ./install.sh --tools         only install what this repo's pre-commit hook needs (gitleaks), then exit
#
# Symlinks mean `git pull` in this clone updates the mods in place. Re-running is safe.
# Core (Hermes source) changes are NOT installed by this script; see core/README.md.
set -euo pipefail

M="$(cd "$(dirname "$0")" && pwd)"
H="${HERMES_HOME:-$HOME/.hermes}"
mode=link community=0 extras=0 tools_only=0
for a in "$@"; do
  case "$a" in
    --tools) tools_only=1 ;;
    --copy) mode=copy ;;
    --community) community=1 ;;
    --extras) extras=1 ;;
    -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

# gitleaks: the pre-commit hook refuses commits without it (this repo is public). Same version as the GitHub check.
GITLEAKS_VERSION=8.28.0
install_gitleaks() {
  if command -v gitleaks >/dev/null 2>&1; then echo "gitleaks: $(command -v gitleaks)"; return 0; fi
  if [ "$(uname -s)" = Darwin ]; then
    command -v brew >/dev/null && brew install gitleaks && return 0
    echo "gitleaks: install Homebrew, then: brew install gitleaks" >&2; return 1
  fi
  local arch; case "$(uname -m)" in x86_64|amd64) arch=x64 ;; aarch64|arm64) arch=arm64 ;; *) arch="" ;; esac
  [ -n "$arch" ] || { echo "gitleaks: no release build for $(uname -m); install it by hand" >&2; return 1; }
  mkdir -p "$HOME/.local/bin"
  curl -sSfL "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_${arch}.tar.gz" \
    | tar -xz -C "$HOME/.local/bin" gitleaks
  echo "gitleaks: installed $HOME/.local/bin/gitleaks ($("$HOME/.local/bin/gitleaks" version))"
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) echo "  add ~/.local/bin to PATH so git hooks find it" >&2 ;; esac
}
git -C "$M" config core.hooksPath .githooks 2>/dev/null || true
if [ "$tools_only" = 1 ]; then install_gitleaks; exit $?; fi
install_gitleaks || echo "  (commits to $M will be refused until gitleaks is installed)"

command -v hermes >/dev/null || { echo "hermes not on PATH" >&2; exit 1; }
mkdir -p "$H/plugins" "$H/desktop-plugins"

place() { # src dst
  local src="$1" dst="$2"
  if [ -L "$dst" ]; then rm "$dst"
  elif [ -e "$dst" ]; then echo "  skip $(basename "$dst"): $dst exists and is not a link (move it away to install)"; return 1
  fi
  if [ "$mode" = copy ]; then cp -R "$src" "$dst"; else ln -s "$src" "$dst"; fi
}

echo "agent plugins -> $H/plugins"
for legacy in blocked-panel user-steps open-asks prompt-coach system-one spin-out owner-recommendation-guard lanes orchestrator kanban-honest-done session-repair push-guard ship-only-guard core-update pool-llm llm-split oauth-keepalive __pycache__; do
  if [ -L "$H/plugins/$legacy" ]; then
    rm "$H/plugins/$legacy"
    echo "  $legacy: retired, removed symlink"
  fi
  hermes plugins disable "$legacy" >/dev/null 2>&1 || true
done
for link in "$H"/plugins/*; do
  if [ -L "$link" ] && [ ! -e "$link" ]; then
    name="$(basename "$link")"
    rm "$link"
    hermes plugins disable "$name" >/dev/null 2>&1 || true
    echo "  $name: pruned dangling symlink"
  fi
done
for d in "$M"/plugins/*/; do
  n="$(basename "$d")"
  [ "$n" = "__pycache__" ] && continue
  [ -f "$d/plugin.yaml" ] || continue
  if grep -q '^retired:' "$d/plugin.yaml" 2>/dev/null; then
    if [ -L "$H/plugins/$n" ]; then
      rm "$H/plugins/$n"
    fi
    hermes plugins disable "$n" >/dev/null 2>&1 || true
    echo "  $n: retired ($(sed -n 's/^retired: *//p' "$d/plugin.yaml")), not installed"; continue
  fi
  if place "${d%/}" "$H/plugins/$n"; then
    echo "  $n"; hermes plugins enable "$n" >/dev/null 2>&1 || echo "  (enable $n by hand: hermes plugins enable $n)"
  fi
done

claude_settings="${CLAUDE_SETTINGS:-$HOME/.claude/settings.json}"
if [ -f "$claude_settings" ] && command -v python3 >/dev/null 2>&1; then
  python3 - "$H" "$M" "$claude_settings" <<'PY'
import json, os, shlex, stat, sys, tempfile

hermes_home, mods_dir, settings_path = sys.argv[1:4]
roots = set()
for base in (hermes_home, mods_dir):
    p = os.path.join(base, "plugins")
    roots.add(os.path.abspath(p))
    roots.add(os.path.realpath(p))

def is_managed_plugin_path(path):
    expanded = os.path.abspath(os.path.expanduser(path))
    if any(expanded.startswith(r + os.sep) for r in roots):
        return True
    return "/hermes-mods/plugins/" in expanded

def hook_script_path(cmd):
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return None
    if not parts:
        return None
    head = os.path.basename(parts[0])
    script = None
    if head.startswith("python") or head in ("sh", "bash"):
        i = 1
        while i < len(parts):
            tok = parts[i]
            if tok in ("-c", "-m") or (head.startswith("python") and tok.startswith(("-c", "-m"))):
                return None
            if tok in ("-W", "-X", "-o", "--check-hash-based-pycs"):
                i += 2
                continue
            if tok == "--":
                script = parts[i + 1] if i + 1 < len(parts) else None
                break
            if tok.startswith("-"):
                i += 1
                continue
            script = tok
            break
    else:
        script = parts[0]
    if not script:
        return None
    expanded = os.path.expandvars(os.path.expanduser(script))
    if "$" in expanded:
        return None
    return expanded

try:
    with open(settings_path, encoding="utf-8") as f:
        data = json.load(f)
except (OSError, ValueError) as exc:
    print(f"  skip claude hook prune ({settings_path}): {exc}", file=sys.stderr)
    sys.exit(0)

if not isinstance(data, dict):
    sys.exit(0)

hooks = data.get("hooks")
if not isinstance(hooks, dict):
    sys.exit(0)

pruned = []
for event, entries in list(hooks.items()):
    if not isinstance(entries, list):
        continue
    kept_entries = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            kept_entries.append(entry)
            continue
        kept_hooks = []
        for h in entry["hooks"]:
            cmd = h.get("command", "") if isinstance(h, dict) else ""
            script = hook_script_path(cmd) if isinstance(cmd, str) else None
            if script and is_managed_plugin_path(script) and not os.path.exists(script):
                pruned.append((event, script))
                continue
            kept_hooks.append(h)
        if kept_hooks:
            entry["hooks"] = kept_hooks
            kept_entries.append(entry)
    hooks[event] = kept_entries

if pruned:
    target_path = os.path.realpath(settings_path)
    mode = stat.S_IMODE(os.stat(target_path).st_mode)
    fd, tmp_path = tempfile.mkstemp(dir=os.path.dirname(target_path), prefix=".settings.", suffix=".tmp")
    try:
        os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    print(f"claude hooks -> {settings_path}")
    for event, script in pruned:
        print(f"  {event}: pruned dead hook {script}")
PY
fi

echo "desktop plugins -> $H/desktop-plugins"
for legacy in blocked-panel user-steps open-asks coach prompt-coach spin-out owner-recommendation-guard lanes orchestrator session-tasks llm-split inbox session-panel runners merge-queues hub-status vetter throughput __pycache__; do
  if [ -L "$H/desktop-plugins/$legacy" ]; then
    rm "$H/desktop-plugins/$legacy"
    echo "  $legacy: retired, removed symlink"
  fi
done
for link in "$H"/desktop-plugins/*; do
  if [ -L "$link" ] && [ ! -e "$link" ]; then
    rm "$link"
    echo "  $(basename "$link"): pruned dangling symlink"
  fi
done
for d in "$M"/desktop-plugins/*/; do
  n="$(basename "$d")"
  [ "$n" = "__pycache__" ] && continue
  place "${d%/}" "$H/desktop-plugins/$n" && echo "  $n"
done

echo "skills -> skills.external_dirs"
cur="$(hermes config get skills.external_dirs 2>/dev/null || true)"
if printf '%s' "$cur" | grep -q "hermes-mods/skills\|$M/skills"; then
  echo "  already set"
elif [ -z "$(printf '%s' "$cur" | tr -d '[:space:][]')" ] || printf '%s' "$cur" | grep -qi "none\|null"; then
  hermes config set skills.external_dirs "[\"$M/skills\"]" >/dev/null && echo "  set to $M/skills"
else
  echo "  skills.external_dirs already has other entries; add $M/skills to it yourself:"; echo "$cur" | sed 's/^/    /'
fi

[ "$community" = 1 ] && { echo "community plugins (hermes-pack.yaml)"; hermes plugins pack install "$M/hermes-pack.yaml"; }
[ "$extras" = 1 ] && { echo "extras (hermes-pack-extras.yaml)"; hermes plugins pack install "$M/hermes-pack-extras.yaml"; }

echo
echo "Done. Restart the gateway / Desktop backend so backend plugins load (desktop plugins hot-reload)."
echo "Shortcuts and core changes: $M/shortcuts.md and $M/core/README.md"
