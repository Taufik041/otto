package runner

import (
	"bytes"
	"encoding/json"
	"fmt"
	"log"
)

// Payload is an action's payload, and a result's: JSON objects.
type Payload = map[string]any

// exception is an error a handler raised (Python: an exception escaping the handler). Process
// turns it into a failed result, the way runner/main.py does.
type exception struct{ msg string }

func (e exception) Error() string { return e.msg }

func raise(format string, args ...any) error { return exception{fmt.Sprintf(format, args...)} }

// keyError is a missing payload key: Python's KeyError, which prints as 'name'.
func keyError(name string) error { return exception{"'" + name + "'"} }

// Runner runs actions for one session.
type Runner struct {
	cfg      Config
	handlers map[string]func(Payload) (Payload, error)
}

func New(cfg Config) *Runner {
	r := &Runner{cfg: cfg}
	r.handlers = map[string]func(Payload) (Payload, error){
		"shell.exec":  r.shellExec,
		"fs.read":     r.fsRead,
		"fs.write":    r.fsWrite,
		"code.search": r.codeSearch,
		"git.status":  r.gitStatus,
		"git.diff":    r.gitDiff,
		"git.commit":  r.gitCommit,
		"fs.replace":  r.fsReplace,
		"git.push":    r.gitPush,
		"git.open_pr": r.gitOpenPR,
	}
	return r
}

// Process runs one message's action. It returns the encoded result to publish (nil when the
// message is dropped: not JSON, or not a JSON object) and whether the runner should stop.
func (r *Runner) Process(body []byte) (result []byte, stop bool) {
	dec := json.NewDecoder(bytes.NewReader(body))
	dec.UseNumber() // keep numbers as written: 5 stays 5, 5.0 stays 5.0
	var v any
	if err := dec.Decode(&v); err != nil || dec.More() {
		log.Printf("[runner] dropped non-JSON message: %s", preview(body))
		return nil, false
	}
	action, isObject := v.(map[string]any)
	if !isObject {
		log.Printf("[runner] dropped message that is not a JSON object: %s", preview(body))
		return nil, false
	}

	kind, hasKind := action["kind"]
	if !hasKind {
		kind = ""
	}
	kindStr := pyStr(kind)
	log.Printf("[runner] %s %s", kindStr, pyStr(action["action_id"]))

	var payload Payload
	ok := false
	name, _ := kind.(string)
	fn := r.handlers[name]
	switch {
	case kind == "control.ping":
		payload, ok = Payload{"exit_code": 0, "pong": true}, true
	case kind == "control.shutdown":
		payload, ok, stop = Payload{"exit_code": 0, "stdout": "shutting down", "stderr": ""}, true, true
	case fn == nil:
		payload = Payload{"exit_code": 1, "stdout": "", "stderr": "Unknown action kind: " + kindStr}
	default:
		in, err := actionPayload(action)
		if err == nil {
			payload, err = fn(in)
		}
		if err != nil {
			payload = Payload{"exit_code": 1, "stdout": "", "stderr": "Exception: " + err.Error() + "\n"}
		} else {
			code, has := payload["exit_code"]
			ok = has && isZero(code)
		}
	}

	out, err := json.Marshal(map[string]any{
		"session_id": action["session_id"],
		"action_id":  action["action_id"],
		"kind":       kindStr + ".result",
		"ok":         ok,
		"payload":    payload,
	})
	if err != nil { // only unencodable values could get here; payloads are built from strings and ints
		out, _ = json.Marshal(map[string]any{"session_id": action["session_id"], "action_id": action["action_id"],
			"kind": kindStr + ".result", "ok": false,
			"payload": Payload{"exit_code": 1, "stdout": "", "stderr": "Exception: " + err.Error() + "\n"}})
	}
	return out, stop
}

func actionPayload(action map[string]any) (Payload, error) {
	p, has := action["payload"]
	if !has {
		return Payload{}, nil
	}
	m, isObject := p.(map[string]any)
	if !isObject {
		return nil, raise("payload must be a JSON object, got %s", pyStr(p))
	}
	return m, nil
}

func isZero(v any) bool {
	switch n := v.(type) {
	case int:
		return n == 0
	case json.Number:
		f, err := n.Float64()
		return err == nil && f == 0
	case float64:
		return n == 0
	}
	return false
}

func preview(b []byte) string {
	if len(b) > 200 {
		b = b[:200]
	}
	return fmt.Sprintf("%q", b)
}
