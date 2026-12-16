# otto-runner (Go)

The process inside each sandbox pod, in Go: it takes the session's actions off
`otto.<sid>.actions`, runs them in the cloned repo, and publishes each result to
`otto.<sid>.results`. It is a port of the Python runner (`runner/`) with the same contract, so
the brain can't tell them apart:

- **The same envelope:** `{session_id, action_id, kind, payload}` in, `{…, kind: "<kind>.result", ok, payload}` out. Messages that aren't a JSON object are acked and dropped.
- **The same handlers:** `shell.exec`, `fs.read`, `fs.write`, `fs.replace`, `code.search`, `git.status`, `git.diff`, `git.commit`, `git.push`, `git.open_pr`, plus `control.ping` and `control.shutdown`.
- **The same rules:**
  - Paths can't leave the workspace, symlinks included.
  - Commands never see `GITHUB_TOKEN`; `git.push` passes it on its own command line and scrubs it from the output.
  - Output is capped at 10,000 characters.
  - Diffs match Python's `difflib` line for line.
- **The same lifecycle:**
  - Results are published before their message is acked, one message at a time (prefetch 1).
  - The runner exits 0 on `control.shutdown`, or after `SANDBOX_IDLE_MINUTES` without an action.
  - It reconnects if the broker drops it.

One static binary (about 7 MB, no runtime), built into the sandbox image as `/app/otto-runner`.
The orchestrator picks the runner with `SANDBOX_RUNNER` (`python` or `go`), passed to the pod as
`OTTO_RUNNER`.

## Layout

| Path | What |
|---|---|
| `cmd/otto-runner` | the binary: serves the bus, or `otto-runner exec` runs one action from stdin |
| `runner/process.go` | the envelope: decode, dispatch, encode |
| `runner/handlers.go`, `git.go`, `github.go` | the handlers |
| `runner/diff.go` | unified diffs, using go-difflib's port of Python's SequenceMatcher |
| `runner/serve.go`, `bus.go` | the loop (idle timer, ack after publish) and RabbitMQ (amqp091-go) |
| `runner/py.go` | the few Python behaviours that show in results (`splitlines`, `str`, errno messages) |

## Testing

```bash
go test -race ./...                                   # the loop, the envelope, paths, helpers
go build -o /tmp/otto-runner ./cmd/otto-runner
OTTO_RUNNER_GO_BIN=/tmp/otto-runner pytest ../tests/test_runner_go_parity.py
```

The parity test runs every handler in both runners on two identical clones of a repo (its own
origin each, a fake GitHub API) and compares the results whole: 61 actions covering edge cases
such as CRLF files, missing final newlines, invalid UTF-8, symlink escapes, timeouts, truncated
output and diffs, popular-line diffs, pushes, and GitHub's errors. CI runs both (`.github/workflows/go.yml`).
