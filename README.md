# Personal Repo Claude

A local dashboard for every folder you have used [Claude Code](https://claude.com/claude-code) in. Find a project, see its past sessions, and pick up where you left off.

![The dashboard, with projects on the left and the selected project's sessions on the right](picture/screenshots/dashboard.png)

- **Resume** a past session, or start a **new session**, in its own terminal window
- **Open the folder** in VS Code or File Explorer
- **Search** by project name, path or session title

## Run it

You need Windows, Python 3.9 or later, and Claude Code. There is nothing else to install.

Double-click `start.bat`, or run:

```
python app.py
```

The dashboard opens at http://127.0.0.1:8765. Close the terminal window to stop it.

## How it works

Claude Code saves each session under `~/.claude/projects`. The dashboard reads those files and groups sessions by the folder they started in, so start `claude` from inside your project folder to keep projects separate.

Claude Code deletes old sessions after a while (30 days by default). The dashboard still lists the project afterwards, because it remembers folder paths in `~/.claude-dashboard/projects.json`.

The session file format is internal to Claude Code and may change between versions.

## Privacy

- Everything stays on your computer. The dashboard makes no outside network requests.
- It only reads your Claude history and never changes it.
- It listens on `127.0.0.1` only, and rejects requests from other websites.

## Tests

```
python -m unittest
```

This is an unofficial project, not affiliated with Anthropic.
