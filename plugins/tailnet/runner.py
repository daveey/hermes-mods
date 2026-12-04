"""Runs under ``token-broker exec``: the broker puts TAILNET_SSH_KEY in this process's environment.

Reads a credential-free job (JSON on stdin), writes the key to a 0600 file in a private tmpfs dir, runs ssh/scp
with a scrubbed environment, deletes the key, prints ONE JSON line {rc, stdout, stderr, seconds}. Output is capped
and any key material is redacted. Stdlib only.
"""
import hashlib
import importlib.util
import ipaddress
import json
import os
import re
import resource
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)


def clean(text, key, cap):
    text = KEY_BLOCK.sub("[redacted key]", text or "")
    for line in (key or "").splitlines():
        if len(line) > 20:
            text = text.replace(line, "[redacted]")
    return text[:cap]


def base_opts(keyfile, known_hosts, isolated=False):
    opts = ["-i", keyfile, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
            "-o", "StrictHostKeyChecking=accept-new", "-o", "UserKnownHostsFile=" + known_hosts,
            "-o", "LogLevel=ERROR", "-o", "ServerAliveInterval=15"]
    return (["-F", "/dev/null"] if isolated else []) + opts


USER_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}")
ADDR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}")


def destination(t):
    """user@addr, refusing anything ssh could read as an option or a shell word (a leading '-', spaces)."""
    user, addr = str(t.get("user") or ""), str(t.get("addr") or "")
    if not USER_RE.fullmatch(user) or not ADDR_RE.fullmatch(addr):
        raise ValueError("target user/addr is not a plain ssh user and address")
    return f"{user}@{addr}"


# Agent marker for the remote shell: `hermes kanban comment` run through tailnet_exec must record
# writer_kind=agent on the target. Stock sshd (macOS, Ubuntu) accepts only `AcceptEnv LANG LC_*`, and the isolated
# mode reads no ssh_config (no SendEnv), so SetEnv sends it regardless of this process's env. Every exec job comes
# from an agent tool, and a marker can only lower a note's authority. Value: the requesting session id, else this.
AGENT_MARKER = "LC_HERMES_AGENT"
AGENT_MARKER_DEFAULT = "tailnet_exec"
SAFE_MARKER_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")


def agent_marker_value(job):
    value = job.get("agent_session")
    if isinstance(value, str) and SAFE_MARKER_VALUE.fullmatch(value.strip()):
        return value.strip()
    return AGENT_MARKER_DEFAULT


def build(job, keyfile, isolated=False, marker=True):
    dest = destination(job["target"])
    opts = base_opts(keyfile, job["known_hosts"], isolated)
    if job.get("via"):
        hop = " ".join(["ssh"] + base_opts(keyfile, job["known_hosts"], isolated)
                       + ["-W", "%h:%p", "--", destination(job["via"])])
        opts += ["-o", "ProxyCommand=" + hop]
    mode = job["mode"]
    # `--` ends ssh/scp option parsing, so user@addr (and the paths) can never be taken as an option.
    if mode == "exec":
        if marker:
            opts += ["-o", f"SetEnv={AGENT_MARKER}={agent_marker_value(job)}"]
        command = extract_command(job["_bounded_extract"]) if job.get("_bounded_extract") else job["command"]
        return ["ssh"] + opts + ["--", dest, command]
    if mode == "put":
        return ["scp", "-q", "-p"] + opts + ["--", job["local"], f"{dest}:{job['remote']}"]
    if mode == "get":
        return ["scp", "-q", "-p"] + opts + ["--", f"{dest}:{job['remote']}", job["local"]]
    raise ValueError("bad mode")


def canonical_address(value):
    value = value.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(value)
        return str(getattr(ip, "ipv4_mapped", None) or ip)
    except ValueError:
        return value


def load_policy():
    # Machine-wide policy, deliberately independent of profile/job configuration.
    path = Path.home() / ".hermes" / "tailnet" / "workload-policy.json"
    try:
        raw = path.read_text()
    except FileNotFoundError:
        if not path.is_symlink():
            return None
        raise ValueError("invalid workload policy: dangling symlink")
    except OSError as exc:
        raise ValueError("invalid workload policy: cannot read file") from exc
    try:
        policy = json.loads(raw)
        if (not isinstance(policy, dict) or set(policy) != {
                "version", "protected_addresses", "protected_aliases", "routing_message"}
                or type(policy["version"]) is not int or policy["version"] != 1):
            raise ValueError("expected version 1 policy fields")
        for field in ("protected_addresses", "protected_aliases"):
            if not isinstance(policy[field], list) or any(
                    not isinstance(v, str) or not v or
                    (field == "protected_aliases" and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", v))
                    for v in policy[field]):
                raise ValueError("invalid " + field)
            policy[field] = {canonical_address(v) for v in policy[field]}
        for addr in policy["protected_addresses"]:
            ipaddress.ip_address(addr)
        if not isinstance(policy["routing_message"], str) or not policy["routing_message"].strip():
            raise ValueError("routing_message must be nonempty")
        return policy
    except (ValueError, TypeError, KeyError) as exc:
        raise ValueError("invalid workload policy: " + str(exc)) from exc


def resolved_target(target):
    addr = canonical_address(target["addr"])
    try:
        ipaddress.ip_address(addr)
        addresses = [addr]
    except ValueError:
        try:
            addresses = list(dict.fromkeys(canonical_address(row[4][0]) for row in
                            socket.getaddrinfo(addr, 22, type=socket.SOCK_STREAM)))
        except OSError as exc:
            raise ValueError("tailnet workload policy: cannot resolve target") from exc
        if not addresses:
            raise ValueError("tailnet workload policy: cannot resolve target")
    return addr, addresses


CP_RECURSIVE_LONG = {"--recursive", "--archive"}
GLOB = re.compile(r"[*?\[\]]|\{[^{}]*,[^{}]*\}")


def bounded_cp(args):
    """A non-recursive `cp` of named files (no -r/-R/-a/--recursive/--archive, no glob or brace operands) copies
    a bounded set of files: a one-file backup before an edit must not need a detour."""
    options = True
    for a in args:
        if options and a == "--":
            options = False
        elif options and a.startswith("--"):
            if a.split("=", 1)[0] in CP_RECURSIVE_LONG:
                return False
        elif options and a.startswith("-") and a != "-":
            if set(a[1:]) & set("rRa"):
                return False
        elif GLOB.search(a):
            return False
    return True


def bounded_extract(command, user):
    """Only a standalone, literal single-archive extraction; never wrappers or shell composition.

    These are remote paths: local resolve()/exists() cannot establish their containment.
    The generated remote prelude below checks physical containment immediately before exec.
    """
    if not isinstance(user, str) or not USER_RE.fullmatch(user):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None  # workload_reason still performs the strict malformed-shell check.
    if len(argv) not in (5, 6):
        return None
    if argv[0] not in {"tar", "bsdtar", "/usr/bin/tar", "/bin/tar",
                       "/usr/bin/bsdtar", "/bin/bsdtar"}:
        return None
    if argv[1] not in {"-xf", "-xzf", "-xvf", "-xzvf", "-xvzf"} or argv[3] != "-C":
        return None
    if len(argv) == 6 and not re.fullmatch(r"--strip-components=[0-9]{1,3}", argv[5]):
        return None
    roots = [f"/Users/{user}/.hermes/", f"/home/{user}/.hermes/"]
    if user == "root":
        roots.append("/root/.hermes/")
    for value in (argv[2], argv[4]):
        if (not re.fullmatch(r"/[A-Za-z0-9_./-]+", value)
                or any(part in (".", "..", "") for part in value.rstrip("/").split("/")[1:])
                or not any(value.startswith(root) for root in roots)):
            return None
    return argv


def extract_command(argv):
    """Runner-owned prelude, not permission to run caller-supplied remote scripts.

    Keep the directory checks and extraction in one SSH invocation. Reject symlinked
    archives and any physical parent/destination outside the actual remote Hermes home.
    Tar retains its default traversal/symlink protections; use only verified source archives.
    """
    archive, dest = argv[2], argv[4]
    parent = archive.rsplit("/", 1)[0]
    return (
        "(unset TAR_OPTIONS TAPE GZIP BZIP BZIP2 XZ_OPT XZ_DEFAULTS; "
        'root=$(cd "$HOME/.hermes" && pwd -P) || exit 126; '
        f"test -f {shlex.quote(archive)} && test ! -L {shlex.quote(archive)} || exit 126; "
        f"parent=$(cd {shlex.quote(parent)} && pwd -P) || exit 126; "
        f"dest=$(cd {shlex.quote(dest)} && pwd -P) || exit 126; "
        'case "$parent/" in "$root/"*) ;; *) exit 126;; esac; '
        'case "$dest/" in "$root/"*) ;; *) exit 126;; esac; '
        # No PATH-selected executable can replace tar after validation.
        + "exec " + shlex.join(["/usr/bin/" + os.path.basename(argv[0]), *argv[1:]]) + ")"
    )


def workload_reason(command, user=None):
    try:
        path = Path(__file__).resolve().parent / "heavy_classifier.py"
        spec = importlib.util.spec_from_file_location("tailnet_heavy_classifier", path)
        if spec is None or spec.loader is None:
            raise ImportError("missing classifier loader")
        guard = importlib.util.module_from_spec(spec)
        import threading as _hermes_threading
        with sys.__dict__.setdefault('_hermes_mods_load_lock', _hermes_threading.RLock()):
            guard._hermes_loading = True
            _prev_mod = sys.modules.get(spec.name)
            sys.modules[spec.name] = guard
            try:
                spec.loader.exec_module(guard)
            except BaseException:
                if _prev_mod is None:
                    sys.modules.pop(spec.name, None)
                else:
                    sys.modules[spec.name] = _prev_mod
                raise
            finally:
                guard.__dict__.pop('_hermes_loading', None)
        tokenize = guard._tokens

        def strict_tokens(text):
            tokens = tokenize(text)
            if tokens is None:
                raise ValueError("tailnet workload policy: cannot classify malformed shell command")
            return tokens

        setattr(guard, "_tokens", strict_tokens)
        if hasattr(guard, "_lexable"):
            def strict_lexable(text, lex, dropped=None):
                # The guard drops lines whose quotes never close; a remote job must not run unclassified text.
                try:
                    lex(text)
                except ValueError:
                    raise ValueError("tailnet workload policy: cannot classify malformed shell command")
                return text

            setattr(guard, "_lexable", strict_lexable)
        # Do not call check_shell: that follows gateway-local scripts and honors opt-outs.
        commands = list(guard.commands(command))
        for argv, _assignments in commands:
            reason = guard.check_argv(argv)
            if reason:
                return reason
            name, args = os.path.basename(argv[0]), argv[1:]
            if name == "cp" and bounded_cp(args):
                continue
            if name in {"tar", "bsdtar"} and bounded_extract(command, user) == argv:
                continue
            if name in {"rsync", "scp", "cp", "ditto", "tar", "bsdtar", "unzip", "dd",
                        "curl", "wget", "rclone", "sftp", "install"}:
                return "unbounded transfer/archive operation; use bounded tailnet_copy instead"
            if name == "xcrun":
                while args and args[0].startswith("-"):
                    args = args[2:] if args[0] in ("--sdk", "-sdk", "--toolchain", "-toolchain") else args[1:]
                if not args:
                    continue
                name, args = os.path.basename(args[0]), args[1:]
                if name in {"rsync", "scp", "cp", "ditto", "tar", "bsdtar", "unzip", "dd",
                            "curl", "wget", "rclone", "sftp", "install"}:
                    return "unbounded transfer/archive operation; use bounded tailnet_copy instead"
            if name == "xcodebuild":
                actions = {"build", "test", "build-for-testing", "test-without-building", "archive"}
                readonly = any(a in ("-version", "-list") or a.startswith("-show") for a in args)
                if actions.intersection(args) or not (readonly or "clean" in args):
                    return "xcodebuild build/test/archive (including default build)"
            if name == "simctl" and set(args) & {"boot", "create", "install", "bootstatus"}:
                return "simctl simulator workload"
            build_actions = {"build", "test", "b", "t"} if name == "cargo" else {"build", "test"}
            if name in ("swift", "cargo") and set(args) & build_actions:
                return name + " build/test (including debug)"
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("tailnet workload policy: classifier unavailable") from exc
    return None


def enforce_workload(job):
    job.pop("_bounded_get", None)  # Internal decision, never supplied by the caller.
    job.pop("_bounded_extract", None)
    policy = load_policy()
    if policy is None:
        return False
    addr = canonical_address(job["target"]["addr"])
    protected = addr in policy["protected_aliases"] or addr in policy["protected_addresses"]
    addresses = None
    if not protected:
        _, addresses = resolved_target(job["target"])
        protected = bool(set(addresses) & policy["protected_addresses"])
    if protected and job["mode"] == "exec":
        reason = workload_reason(job["command"], job["target"]["user"])
        if reason:
            raise ValueError("tailnet workload policy: " + reason + "; " + policy["routing_message"])
        extract = bounded_extract(job["command"], job["target"]["user"])
        if extract:
            job["_bounded_extract"] = extract
    if protected and job["mode"] == "put":
        info = os.stat(job["local"])
        limit = int(job.get("max_bytes") or 0)
        if not stat.S_ISREG(info.st_mode) or info.st_size >= 1024**3 or info.st_size > limit:
            raise ValueError("tailnet workload policy: put size limit (regular file, below 1 GiB and "
                             "within max_bytes); " + policy["routing_message"])
    if protected and job["mode"] == "get":
        remote = job.get("remote", "")
        if (not re.fullmatch(r"/[A-Za-z0-9_./-]+", remote)
                or any(part in (".", "..") for part in remote.split("/"))):
            raise ValueError("tailnet workload policy: get requires a literal absolute path")
        limit = job.get("max_bytes")
        if type(limit) is not int or not 0 < limit <= 25 * 1024**2:
            raise ValueError("tailnet workload policy: get size limit must be within 25 MiB")
        job["_bounded_get"] = True
    # Pin the inspected resolution, including the jump host, and ignore SSH config.
    if addresses is None:
        _, addresses = resolved_target(job["target"])
    job["target"]["addr"] = addresses[0]
    if job.get("via"):
        _, hop_addresses = resolved_target(job["via"])
        job["via"]["addr"] = hop_addresses[0]
    return True


def get_stat_command(remote):
    # The protected-get path validator permits only literal shell/SFTP-safe paths.
    # Check type before stat: directories, devices, FIFOs and final symlinks fail closed.
    return (f"test -f {remote} && test ! -L {remote} && "
            f"{{ size=$(stat -f '%z' {remote} 2>/dev/null) || "
            f"size=$(stat -c '%s' {remote}); }} && printf '%s\\n' \"$size\"")


class PreflightRefused(Exception):
    """The get's remote size probe ran over ssh and refused the copy (ssh_rc: the probe's ssh exit code)."""

    def __init__(self, message, ssh_rc, ssh_stderr=""):
        super().__init__(message)
        self.ssh_rc, self.ssh_stderr = ssh_rc, ssh_stderr


def preflight_get(job, keyfile, env):
    probe = dict(job, mode="exec", command=get_stat_command(job["remote"]))
    # The size probe belongs to a get (scp carries no comment): no agent marker, like the copy itself.
    p = subprocess.run(build(probe, keyfile, True, marker=False), capture_output=True, text=True,
                       timeout=min(int(job.get("timeout") or 120), 30), env=env,
                       stdin=subprocess.DEVNULL)
    value = p.stdout.strip()
    if p.returncode or not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > job["max_bytes"]:
        raise PreflightRefused("tailnet workload policy: remote size preflight failed (regular file within size"
                               " limit required)", p.returncode, p.stderr or "")


def main():
    job = json.load(sys.stdin)
    key = os.environ.pop("TAILNET_SSH_KEY", "")
    try:
        isolated = enforce_workload(job)
    except Exception as exc:
        msg = clean(str(exc), key, 8000)
        print(json.dumps({"rc": 126, "ran": False, "blocked": True, "stdout": "", "stderr": msg,
                          "error": msg, "seconds": 0}))
        return
    if not key.strip():
        # rc 255 like an ssh that could not connect (older callers); "failure" says ssh never ran. ("ran" stays
        # unset: to the plugin it means the runner was reached, i.e. the request was approved.)
        print(json.dumps({"rc": 255, "failure": "no-key",
                          "stdout": "", "stderr": "no key vended by the broker", "seconds": 0}))
        return
    if not key.endswith("\n"):
        key += "\n"
    base = "/dev/shm" if os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK) else None
    d = tempfile.mkdtemp(prefix="tn-", dir=base)
    os.chmod(d, 0o700)
    kf = os.path.join(d, "k")
    cap = int(job.get("cap") or 8000) + 1  # one over, so the caller can tell it was cut
    t0 = time.time()
    try:
        fd = os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(key)
        os.makedirs(os.path.dirname(job["known_hosts"]), exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k not in ("TAILNET_SSH_KEY", "SSH_AUTH_SOCK")}
        if job["mode"] == "put" and os.path.getsize(job["local"]) > int(job.get("max_bytes") or 0):
            raise ValueError("file too large")
        copy_started = False
        local_failure = preflight_failure = False
        try:
            if job.get("_bounded_get"):
                preflight_get(job, kf, env)
                # This is a single-job subprocess. Inherit the hard write bound in scp,
                # so a remote file growing after stat cannot fill local storage.
                resource.setrlimit(resource.RLIMIT_FSIZE, (job["max_bytes"], job["max_bytes"]))
            if job["mode"] == "put" and job.get("sha256"):
                with open(job["local"], "rb") as f:
                    if hashlib.sha256(f.read()).hexdigest() != job["sha256"]:
                        raise ValueError("staged file changed since it was requested/approved; not uploaded")
            copy_started = True
            p = subprocess.run(build(job, kf, isolated), capture_output=True, text=True, errors="replace",
                               timeout=int(job.get("timeout") or 120), env=env, stdin=subprocess.DEVNULL)
            rc, out, err = p.returncode, p.stdout, p.stderr
        except PreflightRefused as exc:
            # ssh ran (the size probe), so this is never a local failure. A probe whose ssh could not connect
            # (255) reads like any unreachable host; otherwise the remote file was refused: failure "preflight".
            rc, out, err = 255, "", f"{type(exc).__name__}: {exc}"
            if exc.ssh_rc == 255:
                err += "; ssh: " + exc.ssh_stderr.strip()[-500:]
            else:
                preflight_failure = True
        except subprocess.TimeoutExpired as exc:
            rc, out, err = 124, (exc.stdout or b"").decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""), "timed out"
        except Exception as exc:
            # A local failure (ssh/scp missing, a refused target, a changed staged file): the job never ran.
            rc, out, err = 255, "", f"{type(exc).__name__}: {exc}"
            local_failure = True
        if job.get("_bounded_get") and copy_started and rc != 0:
            Path(job["local"]).unlink(missing_ok=True)
        if job["mode"] == "get" and rc == 0 and os.path.exists(job["local"]) \
                and os.path.getsize(job["local"]) > int(job.get("max_bytes") or 0):
            os.unlink(job["local"])
            rc, err = 1, "file over the size limit; discarded"
        elif job["mode"] in ("put", "get") and rc == 0:
            out = out or f"copied ({os.path.getsize(job['local'])} bytes locally)"
    finally:
        shutil.rmtree(d, ignore_errors=True)
    result = {"rc": rc, "stdout": clean(out, key, cap), "stderr": clean(err, key, cap),
              "seconds": round(time.time() - t0, 1)}
    if local_failure:
        result["failure"] = "local"
    elif preflight_failure:
        result["failure"] = "preflight"
    print(json.dumps(result))


if __name__ == "__main__":
    main()
