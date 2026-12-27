"""Local dashboard for the folders you have used Claude Code in.

Reads Claude Code's session history (never changes it), serves one page on
127.0.0.1, and opens projects in a terminal, VS Code or File Explorer.
"""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PORT = 8765
HERE = Path(__file__).resolve().parent
HISTORY_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
INDEX_FILE = Path.home() / ".claude-dashboard" / "projects.json"
MARKER = "<title>Claude Projects</title>"
# Set by Claude Code for its own child processes; a new session must not inherit them.
SESSION_ENV = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID")


class ActionError(Exception):
    """An action failed for a reason worth showing to the user."""


# ---------- Reading history ----------

def message_text(row):
    """Return the text a person typed in a user row, or ''."""
    if row.get("type") != "user" or row.get("isMeta") or row.get("isSidechain"):
        return ""
    message = row.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        content = " ".join(
            b["text"] for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        )
    if not isinstance(content, str):
        return ""
    text = " ".join(content.split())
    return "" if text.startswith("<") else text  # "<..." is a command or system note


def read_session(path):
    """Summarise one transcript, or return None if it has no folder."""
    cwd = title = first_message = branch = last = ""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue

            def text(key):
                value = row.get(key)
                return value if isinstance(value, str) else ""

            # The first folder is where the session started, which is where it can be resumed.
            cwd = cwd or text("cwd")
            title = text("aiTitle") or title
            branch = text("gitBranch") or branch
            last = max(last, text("timestamp"))
            first_message = first_message or message_text(row)
    if not cwd:
        return None
    if not last:
        last = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
    return {
        "id": path.stem,
        "cwd": cwd,
        "title": (title or first_message or "Untitled session")[:200],
        "branch": "" if branch == "HEAD" else branch,
        "last": last,
    }


_cache = {}


def read_sessions(history_dir):
    sessions = []
    for path in Path(history_dir).glob("*/*.jsonl"):
        try:
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if _cache.get(path, (None,))[0] != stamp:
                _cache[path] = (stamp, read_session(path))
            session = _cache[path][1]
        except OSError:
            continue  # removed or locked while we were reading
        if session:
            sessions.append(session)
    return sessions


def load_index(index_file):
    """Return {folder: last used} for every folder seen before."""
    try:
        data = json.loads(Path(index_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(v, str)}


def save_index(index_file, index):
    index_file = Path(index_file)
    index_file.parent.mkdir(parents=True, exist_ok=True)
    temp = index_file.with_name(f"{index_file.name}.{secrets.token_hex(4)}.tmp")
    temp.write_text(json.dumps(index, indent=2), encoding="utf-8")
    os.replace(temp, index_file)


def project_id(folder):
    return hashlib.sha256(os.path.normcase(folder).encode("utf-8", "replace")).hexdigest()[:16]


def list_projects(history_dir, index_file):
    """Group sessions by folder, most recently used first."""
    index = load_index(index_file)
    projects = {}

    def project(folder):
        return projects.setdefault(project_id(folder), {
            "id": project_id(folder),
            "path": folder,
            "name": os.path.basename(folder.rstrip("\\/")) or folder,
            "last": "",
            "sessions": [],
        })

    for folder, last in index.items():
        project(folder)["last"] = last
    for session in read_sessions(history_dir):
        entry = project(session["cwd"])
        entry["sessions"].append({k: session[k] for k in ("id", "title", "branch", "last")})
        entry["last"] = max(entry["last"], session["last"])

    result = sorted(projects.values(), key=lambda p: p["last"], reverse=True)
    for entry in result:
        entry["sessions"].sort(key=lambda s: s["last"], reverse=True)
        entry["exists"] = os.path.isdir(entry["path"])

    new_index = {p["path"]: p["last"] for p in result}
    if new_index != index:
        try:
            save_index(index_file, new_index)
        except OSError as error:
            print(f"Could not save {index_file}: {error}", file=sys.stderr)
    return result


# ---------- Opening things ----------

def find_vscode():
    candidates = []
    launcher = shutil.which("code")
    if launcher:
        candidates.append(Path(launcher).resolve().parent.parent / "Code.exe")
    for base in (os.environ.get("LOCALAPPDATA", "") + r"\Programs", os.environ.get("ProgramFiles", "")):
        candidates.append(Path(base) / "Microsoft VS Code" / "Code.exe")
    return next((str(c) for c in candidates if c.is_file()), None)


def launch(action, folder, session_id=None):
    """Start a program for a folder. Arguments are always a list, never a shell string."""
    if action in ("resume", "new"):
        claude = shutil.which("claude")
        if not claude:
            raise ActionError("Could not find the claude command on your PATH.")
        command = [claude] + (["--resume", session_id] if action == "resume" else [])
        env = {k: v for k, v in os.environ.items() if k.upper() not in SESSION_ENV}
        subprocess.Popen(command, cwd=folder, env=env, creationflags=subprocess.CREATE_NEW_CONSOLE)
    elif action == "vscode":
        code = find_vscode()
        if not code:
            raise ActionError("Could not find VS Code.")
        env = {k: v for k, v in os.environ.items() if k.upper() not in SESSION_ENV}
        subprocess.Popen([code, folder], env=env)
    elif action == "explorer":
        os.startfile(folder)
    else:
        raise ActionError("Unknown action.")


# ---------- Web server ----------

class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let two servers share a port

    def __init__(self, port, history_dir=HISTORY_DIR, index_file=INDEX_FILE, launcher=launch):
        super().__init__(("127.0.0.1", port), Handler)
        self.history_dir = history_dir
        self.index_file = index_file
        self.launcher = launcher
        self.token = secrets.token_urlsafe(32)
        self.hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, content_type="application/json; charset=utf-8", extra=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def host_ok(self):
        return self.headers.get("Host", "") in self.server.hosts

    def token_ok(self):
        given = self.headers.get("X-Token", "").encode("utf-8", "replace")
        return secrets.compare_digest(given, self.server.token.encode())

    def do_GET(self):
        if not self.host_ok():
            return self.reply(403, {"error": "Forbidden"})
        if self.path == "/":
            return self.send_page()
        if self.path == "/api/projects":
            if not self.token_ok():
                return self.reply(403, {"error": "Reload the page to reconnect."})
            return self.reply(200, list_projects(self.server.history_dir, self.server.index_file))
        self.reply(404, {"error": "Not found"})

    def send_page(self):
        nonce = secrets.token_urlsafe(16)
        page = (HERE / "index.html").read_text(encoding="utf-8")
        page = page.replace("__NONCE__", nonce).replace("__TOKEN__", self.server.token)
        policy = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        self.reply(200, page.encode("utf-8"), "text/html; charset=utf-8",
                   [("Content-Security-Policy", policy)])

    def do_POST(self):
        origin = self.headers.get("Origin", "")
        origin_ok = origin in {f"http://{host}" for host in self.server.hosts}
        if not (self.host_ok() and origin_ok and self.token_ok()):
            self.close_connection = True
            return self.reply(403, {"error": "Reload the page to reconnect."})
        if self.path != "/api/open":
            return self.reply(404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 < length <= 4096:
                raise ValueError
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict):
                raise ValueError
        except ValueError:
            self.close_connection = True
            return self.reply(400, {"error": "Bad request"})
        try:
            self.open_project(request)
        except ActionError as error:
            return self.reply(400, {"error": str(error)})
        except OSError as error:
            return self.reply(500, {"error": f"Could not open it: {error}"})
        self.reply(200, {"ok": True})

    def open_project(self, request):
        """Look up the folder and session ourselves; the browser only sends IDs."""
        action = request.get("action")
        if action not in ("resume", "new", "vscode", "explorer"):
            raise ActionError("Unknown action.")
        projects = list_projects(self.server.history_dir, self.server.index_file)
        project = next((p for p in projects if p["id"] == request.get("project")), None)
        if not project:
            raise ActionError("That project is no longer listed.")
        if not project["exists"]:
            raise ActionError("That folder no longer exists.")
        session_id = None
        if action == "resume":
            session_id = next((s["id"] for s in project["sessions"] if s["id"] == request.get("session")), None)
            if not session_id:
                raise ActionError("That session is no longer available.")
        self.server.launcher(action, project["path"], session_id)


def already_running(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return MARKER in response.read(4096).decode("utf-8", "replace")
    except (OSError, ValueError):
        return False


def main():
    url = f"http://127.0.0.1:{PORT}/"
    try:
        server = Server(PORT)
    except OSError:
        if already_running(url):
            print(f"Already running at {url}")
            webbrowser.open(url)
            return
        server = Server(0)  # another program has the port, so take any free one
        url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Claude Projects is running at {url}\nClose this window or press Ctrl+C to stop.")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
