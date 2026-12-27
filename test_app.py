import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import app

SESSION = "11111111-2222-3333-4444-555555555555"


class DashboardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.history = self.root / "history"
        self.index = self.root / "data" / "projects.json"
        self.folder = self.root / "my & project"
        self.folder.mkdir()

    def write(self, rows, session=SESSION, directory="encoded"):
        path = self.history / directory / f"{session}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

    def user(self, text, **extra):
        return {"type": "user", "cwd": str(self.folder), "timestamp": "2026-01-01T10:00:00Z",
                "message": {"content": text}, **extra}

    def projects(self):
        return app.list_projects(self.history, self.index)


class HistoryTest(DashboardTest):
    def test_reads_title_branch_and_latest_time(self):
        self.write([
            self.user("hello", gitBranch="main"),
            {"type": "ai-title", "aiTitle": "Build a thing"},
            self.user("later", timestamp="2026-01-02T10:00:00Z"),
        ])
        [project] = self.projects()
        self.assertEqual(project["path"], str(self.folder))
        self.assertTrue(project["exists"])
        self.assertEqual(project["sessions"], [{
            "id": SESSION, "title": "Build a thing", "branch": "main", "last": "2026-01-02T10:00:00Z"}])

    def test_title_falls_back_to_first_typed_message(self):
        self.write([
            self.user("hidden", isMeta=True),
            self.user("<command-name>/clear</command-name>"),
            self.user([{"type": "tool_result", "content": "x"}, {"type": "text", "text": "fix  the bug"}]),
        ])
        self.assertEqual(self.projects()[0]["sessions"][0]["title"], "fix the bug")

    def test_skips_bad_lines_and_files_without_a_folder(self):
        self.write(["{broken", "[1]", "null", {"cwd": 5, "timestamp": None, "message": "x", "type": "user"},
                    self.user("ok")])
        self.write([{"type": "summary"}], session="no-folder")
        [project] = self.projects()
        self.assertEqual([s["title"] for s in project["sessions"]], ["ok"])

    def test_groups_by_starting_folder(self):
        self.write([self.user("a"), self.user("b", cwd=str(self.root))])
        self.assertEqual([p["path"] for p in self.projects()], [str(self.folder)])

    def test_project_is_remembered_after_its_sessions_are_gone(self):
        path = self.write([self.user("a")])
        self.projects()
        path.unlink()
        [project] = self.projects()
        self.assertEqual(project["sessions"], [])

    def test_missing_folder_and_corrupt_index(self):
        self.write([self.user("a", cwd=str(self.root / "gone"))])
        self.index.parent.mkdir()
        self.index.write_text("{oops", encoding="utf-8")
        self.assertFalse(self.projects()[0]["exists"])


class ServerTest(DashboardTest):
    def setUp(self):
        super().setUp()
        self.launched = []
        self.write([self.user("a")])
        self.server = app.Server(0, self.history, self.index, lambda *args: self.launched.append(args))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.project = app.project_id(str(self.folder))

    def call(self, path, body=None, **headers):
        sent = {"X-Token": self.server.token, "Origin": self.base}
        sent.update({k.replace("_", "-"): v for k, v in headers.items()})
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data, sent)
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read()

    def test_page_and_list(self):
        status, page = self.call("/")
        self.assertEqual(status, 200)
        self.assertIn(app.MARKER.encode(), page)
        self.assertNotIn(b"__TOKEN__", page)
        self.assertNotIn(b"__NONCE__", page)
        status, data = self.call("/api/projects")
        self.assertEqual(json.loads(data)[0]["id"], self.project)

    def test_actions_use_the_folder_from_history(self):
        self.assertEqual(self.call("/api/open", {
            "action": "resume", "project": self.project, "session": SESSION, "path": "C:\\evil"})[0], 200)
        self.assertEqual(self.call("/api/open", {"action": "new", "project": self.project})[0], 200)
        self.assertEqual(self.launched, [("resume", str(self.folder), SESSION), ("new", str(self.folder), None)])

    def test_rejects_requests_from_elsewhere(self):
        body = {"action": "new", "project": self.project}
        self.assertEqual(self.call("/api/open", body, X_Token="wrong")[0], 403)
        self.assertEqual(self.call("/api/open", body, Origin="http://evil.example")[0], 403)
        self.assertEqual(self.call("/api/open", body, Host="evil.example")[0], 403)
        self.assertEqual(self.call("/", Host="evil.example")[0], 403)
        self.assertEqual(self.call("/api/projects", X_Token="wrong")[0], 403)
        self.assertEqual(self.launched, [])

    def test_rejects_bad_ids_actions_and_missing_folders(self):
        for body in (
            {"action": "resume", "project": self.project, "session": "--help"},
            {"action": "resume", "project": self.project},
            {"action": "new", "project": "nope"},
            {"action": "format-disk", "project": self.project},
            {"action": ["new"], "project": self.project},
            ["new"],
        ):
            self.assertEqual(self.call("/api/open", body)[0], 400, body)
        self.folder.rmdir()
        self.assertEqual(self.call("/api/open", {"action": "new", "project": self.project})[0], 400)
        self.assertEqual(self.launched, [])


if __name__ == "__main__":
    unittest.main()
