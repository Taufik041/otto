"""The Go runner (runner-go/) returns what the Python runner (runner/) returns.

Both run the same actions, in order, on two identical clones of one repo (each with its own
origin), and every result is compared whole: exit codes, output, diffs and their counts, git
fields, GitHub API handling. The only differences allowed are the ones that can't be the same:
the workspace and origin paths, commit hashes, and the Python traceback after an exception's
first line.

Needs the binary: `go build -o /tmp/otto-runner ./cmd/otto-runner` in runner-go/, then
OTTO_RUNNER_GO_BIN=/tmp/otto-runner pytest tests/test_runner_go_parity.py (skipped without it).
"""
import json
import os
import re
import shutil
import subprocess
import threading
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest

from runner import handlers
from shared import config
from shared.bus import make_action, make_result

GO_BIN = os.environ.get("OTTO_RUNNER_GO_BIN") or shutil.which("otto-runner")
pytestmark = pytest.mark.skipif(not GO_BIN or not os.path.exists(GO_BIN),
                                reason="no Go runner binary (set OTTO_RUNNER_GO_BIN)")

TOKEN = "ghs_paritytesttoken123"


# --- the two runners ----------------------------------------------------------------------------

def python_result(action: dict) -> dict:
    """runner/main.py's process(), without the bus."""
    kind = action.get("kind", "")
    fn = handlers.REGISTRY.get(kind)
    try:
        if kind == "control.ping":
            payload, ok = {"exit_code": 0, "pong": True}, True
        elif kind == "control.shutdown":
            payload, ok = {"exit_code": 0, "stdout": "shutting down", "stderr": ""}, True
        elif not fn:
            payload, ok = {"exit_code": 1, "stdout": "", "stderr": f"Unknown action kind: {kind}"}, False
        else:
            payload = fn(action.get("payload", {}))
            ok = payload.get("exit_code", 1) == 0
    except Exception as e:
        payload, ok = {"exit_code": 1, "stdout": "", "stderr": f"Exception: {e}\n{traceback.format_exc()}"}, False
    return json.loads(json.dumps(make_result(action, ok, payload)))


def go_result(action: dict, env: dict) -> dict:
    r = subprocess.run([GO_BIN, "exec"], input=json.dumps(action), capture_output=True, text=True,
                       env=env, timeout=60, check=True)
    return json.loads(r.stdout)


# --- the repo -----------------------------------------------------------------------------------

def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


SEED = {
    "README.md": "# demo\n\nA small repo.\n",
    "src/app.py": "".join(f"def f{i}():\n    return {i}\n\n" for i in range(20)),
    "big.txt": "".join(f"line {i}\n" for i in range(450)),
    "crlf.txt": "one\r\ntwo\r\nthree\r\n",
    "nonl.txt": "no newline at the end",
    "unicode.txt": "héllo wörld ✓\n" * 3,
    "dup.txt": "same\nsame\nother\n",
    "dashes.txt": "keep\n-- a comment\n++ plus\nkeep too\n",
    "popular.py": "".join("    pass\n" if i % 3 else f"def g{i}():\n" for i in range(300)),
}


@pytest.fixture
def workspaces(tmp_path):
    seed = tmp_path / "seed"
    seed.mkdir()
    for name, text in SEED.items():
        p = seed / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode())
    (seed / "bad.bin").write_bytes(b"\xff\xfeabc")
    os.symlink("/etc", seed / "escape")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "seed")
    out = {}
    for side in ("py", "go"):
        origin = tmp_path / f"{side}-origin.git"
        ws = tmp_path / f"{side}-ws"
        git(tmp_path, "clone", "-q", "--bare", str(seed), str(origin))
        git(tmp_path, "clone", "-q", str(origin), str(ws))
        git(ws, "checkout", "-q", "-b", "otto/s1")
        git(ws, "config", "user.name", "ottoci[bot]")
        git(ws, "config", "user.email", "ottoci[bot]@users.noreply.github.com")
        out[side] = (str(ws), str(origin))
    return out


# --- a fake GitHub API --------------------------------------------------------------------------

class FakeGitHub(BaseHTTPRequestHandler):
    calls: ClassVar[list] = []
    mode = "created"  # or "exists": POST answers 422, GET lists the open PR

    def _send(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGitHub.calls.append(("POST", self.path, body, self.headers["Authorization"]))
        if FakeGitHub.mode == "exists":
            self._send(422, {"message": "Validation Failed",
                             "errors": [{"message": f"A pull request already exists for x:{body['head']}."}]})
        elif FakeGitHub.mode == "forbidden":
            self._send(403, {"message": "Resource not accessible by integration"})
        else:
            self._send(201, {"number": 7, "html_url": "https://github.com/acme/demo/pull/7", "title": body["title"]})

    def do_GET(self):
        FakeGitHub.calls.append(("GET", self.path, None, self.headers["Authorization"]))
        self._send(200, [{"number": 3, "html_url": "https://github.com/acme/demo/pull/3", "title": "older"}])

    def log_message(self, *args):
        pass


@pytest.fixture
def github():
    server = HTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeGitHub.calls = []
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


# --- comparing ----------------------------------------------------------------------------------

def normalize(value, ws, origin):
    if isinstance(value, dict):
        return {k: normalize(v, ws, origin) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v, ws, origin) for v in value]
    if not isinstance(value, str):
        return value
    for path in sorted({ws, os.path.realpath(ws), origin, os.path.realpath(origin)}, key=len, reverse=True):
        value = value.replace(path, "<path>")
    value = re.sub(r"\b[0-9a-f]{7,40}\b", "<sha>", value)
    if value.startswith("Exception: "):  # Python adds its traceback after the message
        value = value.split("\n", 1)[0]
    return value


ACTIONS = [
    # the envelope
    ("control.ping", {}),
    ("control.shutdown", {}),
    ("no.such.kind", {}),
    ("fs.read", {}),  # KeyError: 'path'
    # shell.exec
    ("shell.exec", {"cmd": "echo hi; echo err >&2"}),
    ("shell.exec", {"cmd": "exit 3"}),
    ("shell.exec", {"cmd": "printf 'a\\r\\nb\\rc'"}),
    ("shell.exec", {"cmd": "echo ${GITHUB_TOKEN:-no token}"}),
    ("shell.exec", {"cmd": "head -c 20000 /dev/zero | tr '\\0' x"}),
    ("shell.exec", {"cmd": "for i in $(seq 4000); do printf 'é✓'; done"}),
    ("shell.exec", {"cmd": "pwd"}),
    ("shell.exec", {"cmd": "sleep 3", "timeout": 1}),
    # fs.read
    ("fs.read", {"path": "README.md"}),
    ("fs.read", {"path": "src/app.py", "start_line": 4, "end_line": 9}),
    ("fs.read", {"path": "src/app.py", "start_line": "2", "end_line": 0}),
    ("fs.read", {"path": "src/app.py", "start_line": 9, "end_line": 4}),
    ("fs.read", {"path": "src/app.py", "start_line": 500}),
    ("fs.read", {"path": "src/app.py", "start_line": 0}),
    ("fs.read", {"path": "big.txt"}),
    ("fs.read", {"path": "big.txt", "start_line": 440}),
    ("fs.read", {"path": "crlf.txt"}),
    ("fs.read", {"path": "nonl.txt"}),
    ("fs.read", {"path": "unicode.txt", "start_line": 2, "end_line": 2}),
    ("fs.read", {"path": "missing.txt"}),
    ("fs.read", {"path": "src"}),
    ("fs.read", {"path": "bad.bin"}),
    ("fs.read", {"path": "../outside.txt"}),
    ("fs.read", {"path": "/etc/hostname"}),
    ("fs.read", {"path": "escape/hostname"}),
    ("fs.read", {"path": "src/../README.md"}),
    # fs.write
    ("fs.write", {"path": "new/dir/hello.txt", "content": "hello\nworld\n"}),
    ("fs.write", {"path": "README.md", "content": "# demo\n\nA small repo, now longer.\nMore.\n"}),
    ("fs.write", {"path": "big.txt", "content": "tiny\n"}),
    ("fs.write", {"path": "nonl.txt", "content": "no newline at the end, still"}),
    ("fs.write", {"path": "empty.txt", "content": ""}),
    ("fs.write", {"path": "unicode.txt", "content": "héllo wörld ✓\nchanged ✓✓\nhéllo wörld ✓\n"}),
    ("fs.write", {"path": "popular.py",
                  "content": "".join("    pass\n" if i % 3 else f"def h{i}():\n" for i in range(300))}),
    ("fs.write", {"path": "long.txt", "content": "".join(f"row {i}\n" for i in range(2000))}),
    ("fs.write", {"path": "../escape.txt", "content": "x"}),
    ("fs.write", {"path": "src", "content": "x"}),
    # fs.replace
    ("fs.replace", {"path": "src/app.py", "old_str": "    return 3\n", "new_str": "    return 33\n"}),
    ("fs.replace", {"path": "src/app.py", "old_str": "not there", "new_str": "x"}),
    ("fs.replace", {"path": "dup.txt", "old_str": "same", "new_str": "x"}),
    ("fs.replace", {"path": "crlf.txt", "old_str": "two\r\n", "new_str": "TWO\r\n"}),
    ("fs.replace", {"path": "nonl.txt", "old_str": "still", "new_str": "still\n"}),
    ("fs.replace", {"path": "dashes.txt", "old_str": "-- a comment\n++ plus\n", "new_str": ""}),
    ("fs.replace", {"path": "missing.txt", "old_str": "a", "new_str": "b"}),
    ("fs.replace", {"path": "README.md", "old_str": "x"}),  # KeyError: 'new_str'
    # code.search
    ("code.search", {"pattern": "return 1"}),
    ("code.search", {"pattern": "nothing matches this"}),
    ("code.search", {"pattern": "line"}),
    ("code.search", {"pattern": "-- a"}),
    ("code.search", {"pattern": "(unclosed"}),
    # git
    ("git.status", {}),
    ("git.diff", {}),
    ("git.commit", {"message": "Parity: the runner's changes"}),
    ("git.status", {}),
    ("git.commit", {"message": "nothing to commit"}),
    ("git.push", {}),
    ("git.status", {}),
    ("git.open_pr", {"title": "Parity PR", "body": "From the parity test."}),
]


def run_both(workspaces, monkeypatch, github, actions, token=TOKEN, repo_url="https://github.com/acme/demo.git"):
    (py_ws, py_origin), (go_ws, go_origin) = workspaces["py"], workspaces["go"]
    monkeypatch.setattr(config, "WORKSPACE", py_ws)
    monkeypatch.setattr(config, "GITHUB_TOKEN", token)
    monkeypatch.setattr(config, "REPO_URL", repo_url)
    monkeypatch.setattr(handlers, "API", github)
    if token:
        monkeypatch.setenv("GITHUB_TOKEN", token)  # commands must not see it
    else:
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    env = {k: v for k, v in os.environ.items() if k not in ("REPO_URL", "GITHUB_TOKEN")}
    env |= {"OTTO_WORKSPACE": go_ws, "OTTO_GITHUB_API": github}
    if token:
        env["GITHUB_TOKEN"] = token
    if repo_url is not None:
        env["REPO_URL"] = repo_url

    mismatches = []
    for i, (kind, payload) in enumerate(actions):
        action = make_action("s1", kind, payload)
        py = normalize(python_result(action), py_ws, py_origin)
        go = normalize(go_result(action, env), go_ws, go_origin)
        if py != go:
            mismatches.append((i, kind, payload, py, go))
    return mismatches


def describe(mismatches):
    return "\n\n".join(f"#{i} {kind} {json.dumps(payload)[:120]}\n  python: {json.dumps(py)[:1500]}\n"
                       f"  go:     {json.dumps(go)[:1500]}" for i, kind, payload, py, go in mismatches)


def test_every_action_matches(workspaces, monkeypatch, github):
    FakeGitHub.mode = "created"
    mismatches = run_both(workspaces, monkeypatch, github, ACTIONS)
    assert not mismatches, describe(mismatches)
    # both sent the same pull request, with the token, to the same endpoint
    (py_call, go_call) = [c for c in FakeGitHub.calls if c[0] == "POST"]
    assert py_call == go_call
    assert py_call[1] == "/repos/acme/demo/pulls" and py_call[3] == f"Bearer {TOKEN}"


@pytest.mark.parametrize("mode", ["exists", "forbidden"])
def test_github_errors_match(workspaces, monkeypatch, github, mode):
    FakeGitHub.mode = mode
    actions = [("git.open_pr", {"title": "Again", "base": "main"})]
    assert not (m := run_both(workspaces, monkeypatch, github, actions)), describe(m)
    if mode == "exists":  # both fell back to listing the open PR from the branch
        gets = [c for c in FakeGitHub.calls if c[0] == "GET"]
        assert len(gets) == 2 and gets[0][1] == gets[1][1] == "/repos/acme/demo/pulls?head=acme%3Aotto%2Fs1&state=open"


def test_without_a_token_or_a_repo_url(workspaces, monkeypatch, github):
    actions = [("git.push", {}), ("git.open_pr", {"title": "x"}), ("shell.exec", {"cmd": "echo ok"})]
    assert not (m := run_both(workspaces, monkeypatch, github, actions, token=None)), describe(m)
    actions = [("git.open_pr", {"title": "x"})]
    for url in (None, "https://gitlab.com/acme/demo", ""):
        assert not (m := run_both(workspaces, monkeypatch, github, actions, repo_url=url)), describe(m)


def test_a_detached_head(workspaces, monkeypatch, github):
    for ws, _ in workspaces.values():
        git(ws, "checkout", "-q", "--detach")
    actions = [("git.push", {}), ("git.open_pr", {"title": "x"}), ("git.status", {})]
    assert not (m := run_both(workspaces, monkeypatch, github, actions)), describe(m)


def test_bad_messages_are_dropped():
    for body in (b"not json {", b"\xff\xfe", b"[1, 2]", b'"a string"'):
        r = subprocess.run([GO_BIN, "exec"], input=body, capture_output=True, timeout=30, check=True)
        assert r.stdout == b"", body
