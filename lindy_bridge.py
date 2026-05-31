#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lindy Bridge v2 — one-file installer + WSGI server + ngrok tunnel.

Turns your machine into an HTTP-controllable, sandboxed workspace for an
AI agent (Lindy or any HTTP-capable model). Lindy runs in the cloud, so the
server is reachable only through a public ngrok tunnel — there is no
local-only mode.

    author  : 0xdump
    version : 2

Usage:
    python lindy_bridge.py
    python lindy_bridge.py --reset      # forget saved config
    python lindy_bridge.py --port N     # preferred port (default 5000)
    python lindy_bridge.py --no-color   # disable ANSI colors
    python lindy_bridge.py --quiet      # less console noise
    python lindy_bridge.py --yes        # skip the ngrok safety confirmation

SECURITY: every authorized request can run arbitrary shell commands as you.
The public URL + random token is the ONLY thing protecting your machine.
Treat the token like a root password. Never paste it anywhere public.
"""

from __future__ import annotations

import argparse
import base64
import importlib
import itertools
import json
import logging
import os
import platform
import secrets
import shutil
import socket
import ssl
import string
import subprocess
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime
from functools import wraps
from pathlib import Path

# ───────────────────────── Windows UTF-8 + ANSI bootstrap ─────────────────────────

def _init_windows_console() -> bool:
    if sys.platform != "win32":
        return True
    try:
        subprocess.run("chcp 65001", shell=True, capture_output=True)
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    try:
        import ctypes
        k = ctypes.windll.kernel32
        for hid in (-11, -12):  # STDOUT, STDERR
            h = k.GetStdHandle(hid)
            mode = ctypes.c_ulong(0)
            if k.GetConsoleMode(h, ctypes.byref(mode)):
                k.SetConsoleMode(h, mode.value | 0x0004)  # VT processing
        return True
    except Exception:
        return False

_init_windows_console()

# ───────────────────────────────── Minimal UI ─────────────────────────────────

_COLOR = sys.stdout.isatty() if hasattr(sys.stdout, "isatty") else False
_TTY = _COLOR

class S:
    RESET  = "\x1b[0m"
    BOLD   = "\x1b[1m"
    DIM    = "\x1b[2m"
    ACCENT = "\x1b[38;5;215m"   # warm orange
    OK     = "\x1b[38;5;114m"   # soft green
    ERR    = "\x1b[38;5;203m"   # soft red
    WARN   = "\x1b[38;5;221m"   # soft yellow
    GREY   = "\x1b[38;5;245m"

def paint(text: str, *codes: str) -> str:
    if not _COLOR:
        return text
    return "".join(codes) + text + S.RESET

def disable_color() -> None:
    global _COLOR
    _COLOR = False

def banner() -> None:
    inner = 44
    print()
    print("  " + paint("╭" + "─" * inner + "╮", S.ACCENT))
    for i, row in enumerate((
        "  L I N D Y   B R I D G E",
        "  local agent workspace bridge",
        f"  v2  ·  crafted by 0xdump  ·  python {platform.python_version()}",
    )):
        style = (S.BOLD,) if i == 0 else (S.GREY,)
        print("  " + paint("│", S.ACCENT) + paint(row.ljust(inner), *style) + paint("│", S.ACCENT))
    print("  " + paint("╰" + "─" * inner + "╯", S.ACCENT))
    print()

def rule(width: int = 64) -> None:
    print("  " + paint("─" * width, S.GREY))

def step(n: int, total: int, title: str) -> None:
    print()
    print("  " + paint(f"{n}", S.ACCENT) + paint(f"/{total}", S.GREY) + "  " + paint(title, S.BOLD))

def ok(msg: str) -> None:    print("  " + paint("✓", S.OK)   + " " + msg)
def warn(msg: str) -> None:  print("  " + paint("!", S.WARN) + " " + msg)
def bad(msg: str) -> None:   print("  " + paint("✗", S.ERR)  + " " + msg)
def info(msg: str) -> None:  print("  " + paint("›", S.GREY)  + " " + msg)

class Spinner:
    FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

    def __init__(self, text: str):
        self.text = text
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._result: tuple[str, str] | None = None

    def __enter__(self) -> "Spinner":
        if _COLOR and _TTY:
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
        else:
            print("  · " + self.text)
        return self

    def _spin(self) -> None:
        for frame in itertools.cycle(self.FRAMES):
            if self._stop.is_set():
                break
            sys.stdout.write("\r  " + paint(frame, S.ACCENT) + " " + self.text + " ")
            sys.stdout.flush()
            time.sleep(0.08)

    def done(self, msg: str | None = None) -> None: self._result = ("ok", msg or self.text)
    def fail(self, msg: str | None = None) -> None: self._result = ("err", msg or self.text)

    def __exit__(self, exc_type, exc, tb) -> bool:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.5)
        if _COLOR and _TTY:
            sys.stdout.write("\r" + " " * (len(self.text) + 8) + "\r")
        if exc_type is not None:
            bad(f"{self.text}: {exc}")
        elif self._result and self._result[0] == "ok":
            ok(self._result[1])
        elif self._result and self._result[0] == "err":
            bad(self._result[1])
        return False

def ask(prompt: str, default: str | None = None) -> str:
    suffix = paint(f" [{default}]", S.GREY) if default else ""
    raw = input("  " + paint("?", S.ACCENT) + f" {prompt}{suffix}: ").strip()
    return raw or (default or "")

def ask_yes_no(prompt: str, default: bool = True) -> bool:
    d = "Y/n" if default else "y/N"
    raw = input("  " + paint("?", S.ACCENT) + f" {prompt} [{d}]: ").strip().lower()
    if not raw:
        return default
    return raw in ("y", "yes", "д", "да")

# ─────────────────────────────── Dependencies ───────────────────────────────

REQUIRED = {"flask": "flask", "pyngrok": "pyngrok", "certifi": "certifi"}
OPTIONAL = {"waitress": "waitress"}  # production WSGI server

def _pip_install(pkg: str) -> bool:
    cmd = [sys.executable, "-m", "pip", "install", "--quiet",
           "--disable-pip-version-check", pkg]
    try:
        subprocess.check_call(cmd)
        return True
    except subprocess.CalledProcessError:
        return False

def ensure_deps(total: int) -> None:
    step(1, total, "dependencies")
    missing = []
    for mod, pkg in REQUIRED.items():
        try:
            importlib.import_module(mod)
            ok(mod)
        except ImportError:
            warn(f"{mod} missing")
            missing.append(pkg)
    for mod, pkg in OPTIONAL.items():
        try:
            importlib.import_module(mod)
            ok(f"{mod} (optional)")
        except ImportError:
            info(f"{mod} not installed — will fall back to dev server")
    for pkg in missing:
        with Spinner(f"pip install {pkg}") as sp:
            if _pip_install(pkg):
                sp.done(f"installed {pkg}")
            else:
                sp.fail(f"failed to install {pkg}")
                bad("Cannot continue. Try: python -m pip install --upgrade pip")
                sys.exit(1)
    if missing:
        importlib.invalidate_caches()
    ok("dependencies ready")

# bootstrap before importing third-party deps
ensure_deps(total=5)

from flask import Flask, request, jsonify  # noqa: E402
from pyngrok import ngrok, conf as ngrok_conf  # noqa: E402

# Fix TLS verification for the ngrok binary download. On Windows, Python often
# has no usable CA bundle, so pyngrok's HTTPS download fails with
# "CERTIFICATE_VERIFY_FAILED". Point urllib/ssl at certifi's trusted roots.
try:
    import certifi  # noqa: E402
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())
    _CA_CTX = ssl.create_default_context(cafile=certifi.where())
    ssl._create_default_https_context = lambda *a, **k: _CA_CTX  # type: ignore[attr-defined]
except Exception:
    pass

# ──────────────────────────────── Config ────────────────────────────────

CONFIG_PATH = Path.home() / ".lindy_bridge.json"

def load_config() -> dict:
    if CONFIG_PATH.is_file():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}

def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except Exception:
            pass
    except Exception as e:
        warn(f"could not save config: {e}")

def gen_token(nbytes: int = 48) -> str:
    # 48 cryptographically-random bytes ≈ 64 url-safe chars (~384 bits entropy).
    return secrets.token_urlsafe(nbytes)

def setup_workspace(cfg: dict, total: int) -> Path:
    step(2, total, "workspace")
    default = cfg.get("workspace") or str(Path.home() / "LindyWorkspace")
    while True:
        raw = ask("workspace path", default)
        try:
            chosen = Path(raw).expanduser().resolve()
            chosen.mkdir(parents=True, exist_ok=True)
            probe = chosen / ".lindy_write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except Exception as e:
            bad(f"cannot use {raw}: {e}")
            continue
        ok(paint(str(chosen), S.ACCENT))
        cfg["workspace"] = str(chosen)
        save_config(cfg)
        return chosen

def setup_token(cfg: dict, total: int) -> str:
    step(3, total, "api token")
    existing = cfg.get("token")
    if existing and len(existing) >= 16 and ask_yes_no("reuse saved token?", True):
        ok("token: " + paint(existing, S.WARN))
        return existing
    token = gen_token()
    cfg["token"] = token
    save_config(cfg)
    ok("generated: " + paint(token, S.WARN))
    return token

def _current_authtoken() -> str | None:
    try:
        return ngrok_conf.get_default().auth_token
    except Exception:
        return None

def ensure_ngrok_binary() -> None:
    """Download the ngrok binary if missing, handling the common Windows SSL
    'CERTIFICATE_VERIFY_FAILED' error: first try with certifi's CA bundle, then
    (last resort, with a loud warning) without TLS verification."""
    try:
        ngrok_path = ngrok_conf.get_default().ngrok_path
        if ngrok_path and os.path.isfile(ngrok_path):
            return
    except Exception:
        pass
    with Spinner("downloading ngrok binary") as sp:
        try:
            ngrok.install_ngrok()
            sp.done("ngrok binary ready")
            return
        except Exception as e:
            sp.fail(f"download failed: {e}")
    warn("HTTPS download failed — your network may be intercepting TLS.")
    warn("retrying once without certificate verification...")
    old_ctx = getattr(ssl, "_create_default_https_context", None)
    try:
        ssl._create_default_https_context = ssl._create_unverified_context  # type: ignore[attr-defined]
        with Spinner("downloading ngrok binary (no verify)") as sp:
            ngrok.install_ngrok()
            sp.done("ngrok binary ready")
    except Exception as e:
        bad(f"could not download ngrok: {e}")
        info("manual fix: grab ngrok.exe from https://ngrok.com/download and put it")
        info("on PATH, or run `pip install --upgrade certifi`, then rerun.")
        sys.exit(1)
    finally:
        if old_ctx is not None:
            ssl._create_default_https_context = old_ctx  # type: ignore[attr-defined]

def setup_ngrok(cfg: dict, total: int) -> str:
    step(4, total, "ngrok")
    ensure_ngrok_binary()
    token = os.environ.get("NGROK_AUTHTOKEN") or cfg.get("ngrok_authtoken") or _current_authtoken()
    if token:
        try:
            ngrok.set_auth_token(token)
            ok("authtoken loaded")
            return token
        except Exception as e:
            warn(f"saved token rejected: {e}")
    info("get a free token: https://dashboard.ngrok.com/get-started/your-authtoken")
    while True:
        raw = ask("paste ngrok authtoken", "")
        if not raw:
            bad("an ngrok authtoken is required — Lindy runs in the cloud and needs a public URL")
            continue
        try:
            ngrok.set_auth_token(raw)
            cfg["ngrok_authtoken"] = raw
            save_config(cfg)
            ok("authtoken saved")
            return raw
        except Exception as e:
            bad(f"invalid token: {e}")

def start_tunnel(port: int) -> str | None:
    with Spinner("opening ngrok tunnel") as sp:
        try:
            tunnel = ngrok.connect(addr=port, proto="http")
            url = tunnel.public_url
            if url.startswith("http://"):
                url = "https://" + url[len("http://"):]
            sp.done("tunnel up: " + paint(url, S.ACCENT))
            return url
        except Exception as e:
            sp.fail(f"tunnel failed: {e}")
            return None

# ──────────────────────────────── Server ────────────────────────────────

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 900
MAX_JOBS = 64
MAX_BATCH = 50
MAX_FILE_READ_BYTES = 10 * 1024 * 1024
AUTH_WINDOW = 300           # seconds
AUTH_MAX_FAILURES = 10

app = Flask(__name__)
log = logging.getLogger("lindy")

_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_auth_fails: dict[str, deque] = defaultdict(deque)
_auth_lock = threading.Lock()

# configured in main()
WORKSPACE_DIR = Path.cwd()
SECRET_TOKEN = ""

def decode_bytes(b: bytes) -> str:
    """Decode subprocess output. utf-8 FIRST (so program output is not mojibake),
    then Windows ANSI/OEM codepages, finally a lossy fallback."""
    if not b:
        return ""
    for enc in ("utf-8", "cp1251", "cp866", "utf-16"):
        try:
            return b.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return b.decode("utf-8", errors="replace")

def safe_path(rel: str | None) -> Path:
    if not rel:
        return WORKSPACE_DIR
    p_in = Path(rel)
    p = p_in.resolve() if p_in.is_absolute() else (WORKSPACE_DIR / p_in).resolve()
    try:
        p.relative_to(WORKSPACE_DIR)
    except ValueError:
        raise PermissionError(f"Path escapes workspace: {p}")
    return p

def _client_ip() -> str:
    return request.headers.get("X-Forwarded-For", request.remote_addr or "?").split(",")[0].strip()

def _extract_token() -> str:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    if request.headers.get("X-Auth-Token"):
        return request.headers["X-Auth-Token"].strip()
    data = request.get_json(silent=True)
    if isinstance(data, dict) and data.get("token"):
        return str(data["token"])
    return ""  # NOTE: query-string tokens are intentionally NOT accepted (they leak into logs)

def _rate_limited(ip: str) -> bool:
    now = time.time()
    with _auth_lock:
        q = _auth_fails[ip]
        while q and now - q[0] > AUTH_WINDOW:
            q.popleft()
        return len(q) >= AUTH_MAX_FAILURES

def _record_fail(ip: str) -> None:
    with _auth_lock:
        _auth_fails[ip].append(time.time())

def auth_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        ip = _client_ip()
        if _rate_limited(ip):
            return jsonify({"error": "Too many failed attempts. Try later."}), 429
        provided = _extract_token()
        if not provided or not secrets.compare_digest(provided, SECRET_TOKEN):
            _record_fail(ip)
            log.warning(f"Unauthorized from {ip}")
            return jsonify({"error": "Unauthorized"}), 401
        return fn(*a, **kw)
    return wrapper

def run_cmd(command: str, cwd: Path | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    cwd = cwd or WORKSPACE_DIR
    start = time.time()
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        r = subprocess.run(
            command, shell=True, capture_output=True, cwd=str(cwd),
            timeout=min(timeout, MAX_TIMEOUT), creationflags=creationflags,
        )
        return {
            "command": command, "cwd": str(cwd),
            "stdout": decode_bytes(r.stdout), "stderr": decode_bytes(r.stderr),
            "exit_code": r.returncode, "duration_sec": round(time.time() - start, 2),
        }
    except subprocess.TimeoutExpired as e:
        return {
            "command": command, "cwd": str(cwd),
            "stdout": decode_bytes(e.stdout or b""),
            "stderr": decode_bytes(e.stderr or b"") + "\n[TIMEOUT]",
            "exit_code": -1, "duration_sec": round(time.time() - start, 2), "timeout": True,
        }
    except Exception as e:
        return {"command": command, "cwd": str(cwd), "error": str(e), "exit_code": -1}

@app.route("/health", methods=["GET"])
def health():
    # Minimal info when unauthenticated; full details only with a valid token.
    base = {"ok": True, "time": datetime.now().isoformat()}
    provided = _extract_token()
    if provided and secrets.compare_digest(provided, SECRET_TOKEN):
        with _jobs_lock:
            jobs_count = len(_jobs)
        base.update({
            "workspace": str(WORKSPACE_DIR), "python": sys.version,
            "platform": sys.platform, "jobs": jobs_count,
        })
    return jsonify(base)

@app.route("/execute", methods=["POST"])
@auth_required
def execute():
    d = request.get_json(silent=True) or {}
    cmd = d.get("command")
    if not cmd:
        return jsonify({"error": "No command"}), 400
    try:
        cwd = safe_path(d.get("cwd", ""))
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    result = run_cmd(cmd, cwd=cwd, timeout=int(d.get("timeout", DEFAULT_TIMEOUT)))
    log.info(f"EXEC: {cmd[:80]} -> exit={result.get('exit_code')}")
    return jsonify(result)

@app.route("/batch", methods=["POST"])
@auth_required
def batch():
    d = request.get_json(silent=True) or {}
    cmds = d.get("commands") or []
    if not isinstance(cmds, list) or not cmds:
        return jsonify({"error": "commands must be a non-empty array"}), 400
    if len(cmds) > MAX_BATCH:
        return jsonify({"error": f"too many commands (max {MAX_BATCH})"}), 400
    stop_on_error = d.get("stop_on_error", True)
    try:
        cwd = safe_path(d.get("cwd", ""))
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    timeout = int(d.get("timeout", DEFAULT_TIMEOUT))
    results = []
    for c in cmds:
        r = run_cmd(c, cwd=cwd, timeout=timeout)
        results.append(r)
        if stop_on_error and r.get("exit_code", 0) != 0:
            break
    return jsonify({"results": results, "completed": len(results), "total": len(cmds)})

@app.route("/file/write", methods=["POST"])
@auth_required
def file_write():
    d = request.get_json(silent=True) or {}
    rel = d.get("path")
    if not rel:
        return jsonify({"error": "path required"}), 400
    try:
        p = safe_path(rel)
        if p == WORKSPACE_DIR:
            return jsonify({"error": "Refusing to write workspace root as a file"}), 400
        p.parent.mkdir(parents=True, exist_ok=True)
        content = d.get("content", "")
        if d.get("encoding") == "base64":
            data = base64.b64decode(content)
        else:
            data = (content if isinstance(content, str) else json.dumps(content)).encode("utf-8")
        with open(p, "ab" if d.get("append") else "wb") as f:
            f.write(data)
        log.info(f"WRITE: {p} ({len(data)} bytes)")
        return jsonify({"ok": True, "path": str(p), "bytes": len(data)})
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/file/read", methods=["POST"])
@auth_required
def file_read():
    d = request.get_json(silent=True) or {}
    rel = d.get("path")
    if not rel:
        return jsonify({"error": "path required"}), 400
    max_bytes = max(1, min(int(d.get("max_bytes", 1_000_000)), MAX_FILE_READ_BYTES))
    try:
        p = safe_path(rel)
        if not p.is_file():
            return jsonify({"error": "Not a file", "path": str(p)}), 404
        size = p.stat().st_size
        with open(p, "rb") as f:
            raw = f.read(max_bytes)
        if d.get("encoding") == "base64":
            return jsonify({"path": str(p), "content": base64.b64encode(raw).decode(),
                            "encoding": "base64", "size": size, "truncated": size > max_bytes})
        return jsonify({"path": str(p), "content": decode_bytes(raw), "encoding": "utf-8",
                        "size": size, "truncated": size > max_bytes})
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/file/delete", methods=["POST"])
@auth_required
def file_delete():
    d = request.get_json(silent=True) or {}
    rel = d.get("path")
    if not rel:
        return jsonify({"error": "path required"}), 400
    try:
        p = safe_path(rel)
        if p == WORKSPACE_DIR:
            return jsonify({"error": "Refusing to delete workspace root"}), 400
        if not p.exists():
            return jsonify({"error": "Not found", "path": str(p)}), 404
        if p.is_dir():
            shutil.rmtree(p) if d.get("recursive") else p.rmdir()
        else:
            p.unlink()
        log.info(f"DELETE: {p}")
        return jsonify({"ok": True, "path": str(p)})
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/file/move", methods=["POST"])
@auth_required
def file_move():
    d = request.get_json(silent=True) or {}
    src_rel, dst_rel = d.get("src"), d.get("dst")
    if not src_rel or not dst_rel:
        return jsonify({"error": "src and dst required"}), 400
    try:
        src, dst = safe_path(src_rel), safe_path(dst_rel)
        if not src.exists():
            return jsonify({"error": "src not found", "src": str(src)}), 404
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        log.info(f"MOVE: {src} -> {dst}")
        return jsonify({"ok": True, "src": str(src), "dst": str(dst)})
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route("/file/list", methods=["POST"])
@auth_required
def file_list():
    d = request.get_json(silent=True) or {}
    max_depth = max(1, int(d.get("max_depth", 3)))
    include_hidden = d.get("include_hidden", False)
    try:
        root = safe_path(d.get("path", ""))
        items = []
        for dirpath, dirs, files in os.walk(root):
            depth = Path(dirpath).relative_to(root).parts
            if len(depth) >= max_depth:
                dirs[:] = []
            if not include_hidden:
                dirs[:] = [x for x in dirs if not x.startswith(".") and x not in ("__pycache__", "node_modules", ".git")]
                files = [x for x in files if not x.startswith(".")]
            for f in files:
                fp = Path(dirpath) / f
                try:
                    size = fp.stat().st_size
                except Exception:
                    size = -1
                items.append({"path": str(fp.relative_to(WORKSPACE_DIR)), "size": size, "type": "file"})
            for dr in dirs:
                items.append({"path": str((Path(dirpath) / dr).relative_to(WORKSPACE_DIR)), "type": "dir"})
        return jsonify({"root": str(root), "items": items, "count": len(items)})
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except Exception as e:
        return jsonify({"error": str(e)}), 500

def _cleanup_finished_jobs() -> None:
    with _jobs_lock:
        if len(_jobs) <= MAX_JOBS:
            return
        finished = [(jid, j) for jid, j in _jobs.items() if j["proc"].poll() is not None]
        finished.sort(key=lambda kv: kv[1]["started"])
        while len(_jobs) > MAX_JOBS and finished:
            jid, _ = finished.pop(0)
            _jobs.pop(jid, None)

@app.route("/job/start", methods=["POST"])
@auth_required
def job_start():
    d = request.get_json(silent=True) or {}
    cmd = d.get("command")
    if not cmd:
        return jsonify({"error": "No command"}), 400
    try:
        cwd = safe_path(d.get("cwd", ""))
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    _cleanup_finished_jobs()
    job_id = uuid.uuid4().hex[:12]
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=str(cwd),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=creationflags)
    except Exception as e:
        return jsonify({"error": f"spawn failed: {e}"}), 500
    with _jobs_lock:
        _jobs[job_id] = {"proc": proc, "cmd": cmd, "started": time.time(),
                         "output": b"", "cwd": str(cwd)}

    def reader(jid: str, p: subprocess.Popen) -> None:
        buf = b""
        for line in iter(p.stdout.readline, b""):
            buf += line
            if len(buf) > 2_000_000:
                buf = buf[-2_000_000:]
            with _jobs_lock:
                if jid in _jobs:
                    _jobs[jid]["output"] = buf
        try:
            p.stdout.close()
        except Exception:
            pass
        p.wait()

    threading.Thread(target=reader, args=(job_id, proc), daemon=True).start()
    log.info(f"JOB START [{job_id}]: {cmd[:80]}")
    return jsonify({"job_id": job_id, "started": True, "cwd": str(cwd)})

@app.route("/job/status", methods=["POST"])
@auth_required
def job_status():
    d = request.get_json(silent=True) or {}
    jid = d.get("job_id")
    tail = max(0, int(d.get("tail", 4000)))
    with _jobs_lock:
        j = _jobs.get(jid)
        if not j:
            return jsonify({"error": "Unknown job"}), 404
        proc = j["proc"]
        running = proc.poll() is None
        out = decode_bytes(j["output"])
        started = j["started"]
    return jsonify({"job_id": jid, "running": running,
                    "exit_code": None if running else proc.returncode,
                    "duration_sec": round(time.time() - started, 2),
                    "output_tail": out[-tail:] if tail else out, "output_size": len(out)})

@app.route("/job/stop", methods=["POST"])
@auth_required
def job_stop():
    d = request.get_json(silent=True) or {}
    jid = d.get("job_id")
    with _jobs_lock:
        j = _jobs.get(jid)
        if not j:
            return jsonify({"error": "Unknown job"}), 404
        proc = j["proc"]
    try:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    return jsonify({"ok": True, "job_id": jid})

@app.route("/job/list", methods=["POST"])
@auth_required
def job_list():
    with _jobs_lock:
        items = []
        for jid, j in _jobs.items():
            proc = j["proc"]
            running = proc.poll() is None
            items.append({"job_id": jid, "cmd": j["cmd"][:200], "cwd": j["cwd"],
                          "running": running, "exit_code": None if running else proc.returncode,
                          "duration_sec": round(time.time() - j["started"], 2),
                          "output_size": len(j["output"])})
    return jsonify({"jobs": items, "count": len(items)})

@app.route("/env", methods=["POST"])
@auth_required
def env_route():
    tools = ["python", "pip", "node", "npm", "git", "dotnet", "java", "go", "cargo", "code", "docker", "rustc"]
    out = {}
    for t in tools:
        r = run_cmd(f"{t} --version", timeout=10)
        text = (r.get("stdout", "") + r.get("stderr", "")).strip()
        out[t] = text.splitlines()[0] if (r.get("exit_code") == 0 and text) else None
    return jsonify({"workspace": str(WORKSPACE_DIR), "tools": out,
                    "python_exe": sys.executable, "platform": platform.platform()})

@app.errorhandler(404)
def not_found(e):
    return jsonify({"error": "Not found", "path": request.path}), 404

@app.errorhandler(500)
def server_error(e):
    log.exception("Server error")
    return jsonify({"error": "Internal server error"}), 500

# ──────────────────────────── Lindy prompt ────────────────────────────

PROMPT = """\
Ты — продвинутый ИИ-разработчик. Управляй моей рабочей папкой на локальном ПК
через Lindy Bridge. Используй встроенный HTTP Request для ВСЕХ операций.

Base URL : __BASE_URL__
Токен    : __TOKEN__

Авторизация: передавай токен в JSON-теле поле \"token\" ИЛИ в заголовке
\"Authorization: Bearer <token>\". Токен в URL НЕ принимается.

Endpoints (POST + JSON, кроме /health):
  GET  /health        пинг (детали — только с токеном)
  POST /execute       token, command, cwd?, timeout?
  POST /batch         token, commands[], stop_on_error?, cwd?, timeout?   (макс 50)
  POST /file/write    token, path, content, encoding?(utf-8|base64), append?
  POST /file/read     token, path, encoding?, max_bytes?
  POST /file/delete   token, path, recursive?
  POST /file/move     token, src, dst
  POST /file/list     token, path?, max_depth?, include_hidden?
  POST /job/start     token, command, cwd?           → фоновые задачи
  POST /job/status    token, job_id, tail?
  POST /job/stop      token, job_id
  POST /job/list      token
  POST /env           token                            → список тулзов

ПРАВИЛА:
  - Файлы с кодом создавай ТОЛЬКО через /file/write (никаких echo многострочно).
  - Длинные сборки/установки — через /job/start + /job/status, не /execute.
  - exit_code != 0 → читай stderr и исправляй.
  - Выход за workspace вернёт 403.
  - Начни с GET /health и POST /env, потом спроси какой проект делать.

— Lindy Bridge · by 0xdump
"""

def print_prompt(base_url: str, token: str, workspace: Path) -> None:
    text = PROMPT.replace("__BASE_URL__", base_url).replace("__TOKEN__", token)
    print()
    rule()
    print("  " + paint("ready", S.OK, S.BOLD) + paint(" — copy this prompt into a new Lindy chat", S.GREY))
    rule()
    print()
    for line in text.splitlines():
        if base_url and base_url in line:
            print("  " + line.replace(base_url, paint(base_url, S.ACCENT)))
        elif token in line:
            print("  " + line.replace(token, paint(token, S.WARN)))
        else:
            print("  " + paint(line, S.GREY))
    print()
    rule()
    print("  " + paint("lindy bridge", S.ACCENT, S.BOLD) + paint("  ·  crafted by ", S.GREY) + paint("0xdump", S.ACCENT))
    try:
        out = workspace / "lindy_prompt.txt"
        out.write_text(text, encoding="utf-8")
        info("saved a copy to " + paint(str(out), S.ACCENT))
    except Exception:
        pass

# ──────────────────────────── Ports + serving ────────────────────────────

def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) != 0

def pick_port(preferred: int = 5000) -> int:
    for p in [preferred] + list(range(5001, 5050)):
        if port_free(p):
            return p
    return preferred

def serve(host: str, port: int, quiet: bool) -> None:
    """Prefer waitress (production WSGI). Fall back to Flask dev server."""
    try:
        from waitress import serve as waitress_serve
        ok("server: waitress (production)")
        waitress_serve(app, host=host, port=port, threads=8, _quiet=True)
    except ImportError:
        warn("waitress not installed — using Flask dev server (fine for personal use)")
        logging.getLogger("werkzeug").setLevel(logging.ERROR if quiet else logging.WARNING)
        app.run(host=host, port=port, threaded=True, use_reloader=False)

# ──────────────────────────────── Main ────────────────────────────────

def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Lindy Bridge v2")
    ap.add_argument("--reset", action="store_true", help="forget saved config")
    ap.add_argument("--port", type=int, default=5000, help="preferred port (default 5000)")
    ap.add_argument("--no-color", action="store_true", help="disable ANSI colors")
    ap.add_argument("--quiet", action="store_true", help="suppress server noise")
    ap.add_argument("--yes", action="store_true", help="skip the ngrok safety confirmation")
    return ap.parse_args()

def main() -> None:
    global WORKSPACE_DIR, SECRET_TOKEN
    args = parse_args()
    if args.no_color:
        disable_color()

    banner()

    if args.reset:
        try:
            CONFIG_PATH.unlink(missing_ok=True)
            ok(f"config wiped: {CONFIG_PATH}")
        except Exception as e:
            warn(f"could not wipe config: {e}")

    cfg = load_config()
    WORKSPACE_DIR = setup_workspace(cfg, total=5)
    SECRET_TOKEN = setup_token(cfg, total=5)
    setup_ngrok(cfg, total=5)

    log_file = WORKSPACE_DIR / "_lindy_server.log"
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s [%(levelname)s] %(message)s",
                        handlers=[logging.FileHandler(log_file, encoding="utf-8")],
                        force=True)

    step(5, 5, "server")
    port = pick_port(args.port)
    if port != args.port:
        warn(f"port {args.port} busy — using {port}")

    print()
    warn(paint("ngrok will expose REMOTE COMMAND EXECUTION on your PC.", S.WARN))
    warn("Anyone with the public URL + token can run commands as you.")
    if not (args.yes or ask_yes_no("open the public tunnel?", False)):
        bad("aborted — a public tunnel is required for cloud Lindy")
        sys.exit(0)

    public_url = start_tunnel(port)
    if not public_url:
        bad("could not open ngrok tunnel — cannot continue")
        sys.exit(1)

    # The server still binds to 127.0.0.1; ngrok forwards the public URL to it.
    ok("public URL : " + paint(public_url, S.ACCENT))
    ok("workspace  : " + paint(str(WORKSPACE_DIR), S.ACCENT))
    ok("log file   : " + paint(str(log_file), S.GREY))

    base_url = public_url
    print_prompt(base_url, SECRET_TOKEN, WORKSPACE_DIR)

    print()
    info("server running — press " + paint("Ctrl+C", S.WARN) + " to stop")
    print()

    try:
        serve(host="127.0.0.1", port=port, quiet=args.quiet)
    except KeyboardInterrupt:
        print()
        warn("shutting down...")
    finally:
        try:
            ngrok.kill()
        except Exception:
            pass
        with _jobs_lock:
            for j in _jobs.values():
                try:
                    if j["proc"].poll() is None:
                        j["proc"].terminate()
                except Exception:
                    pass
        ok("bye 👋")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        bad(f"fatal: {e}")
        sys.exit(1)