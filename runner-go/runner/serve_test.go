package runner

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type fakeMsg struct {
	acked, nacked bool
	order         *[]string
	name          string
}

func message(t *testing.T, body string, order *[]string) (Message, *fakeMsg) {
	t.Helper()
	f := &fakeMsg{order: order, name: body}
	return Message{
		Body: []byte(body),
		Ack:  func() error { f.acked = true; *order = append(*order, "ack"); return nil },
		Nack: func() error { f.nacked = true; *order = append(*order, "nack"); return nil },
	}, f
}

func action(kind string, payload map[string]any) string {
	b, _ := json.Marshal(map[string]any{"session_id": "s1", "action_id": "a-" + kind, "kind": kind, "payload": payload})
	return string(b)
}

func newRunner(t *testing.T) *Runner {
	t.Helper()
	return New(Config{SessionID: "s1", Workspace: t.TempDir(), IdleMinutes: 30, GitHubAPI: "http://127.0.0.1:1"})
}

func decode(t *testing.T, b []byte) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(b, &m); err != nil {
		t.Fatalf("result is not JSON: %v: %s", err, b)
	}
	return m
}

func TestServePublishesEachResultBeforeAckingAndStopsOnShutdown(t *testing.T) {
	r := newRunner(t)
	var order []string
	msgs := make(chan Message, 4)
	echo, echoMsg := message(t, action("shell.exec", map[string]any{"cmd": "echo hi"}), &order)
	junk, junkMsg := message(t, "not json {", &order)
	stop, stopMsg := message(t, action("control.shutdown", nil), &order)
	after, afterMsg := message(t, action("control.ping", nil), &order)
	msgs <- echo
	msgs <- junk
	msgs <- stop
	msgs <- after

	var published [][]byte
	reason, err := r.Serve(context.Background(), msgs, func(b []byte) error {
		published = append(published, b)
		order = append(order, "publish")
		return nil
	}, time.Minute)

	if err != nil || reason != "shutdown" {
		t.Fatalf("Serve = %q, %v; want shutdown", reason, err)
	}
	if !echoMsg.acked || !junkMsg.acked || !stopMsg.acked || afterMsg.acked {
		t.Fatalf("acks: echo %v junk %v shutdown %v after %v", echoMsg.acked, junkMsg.acked, stopMsg.acked, afterMsg.acked)
	}
	if got := strings.Join(order, ","); got != "publish,ack,ack,publish,ack" {
		t.Fatalf("order = %s (a result goes out before its message is acked; junk gets no result)", got)
	}
	first := decode(t, published[0])
	payload := first["payload"].(map[string]any)
	if first["kind"] != "shell.exec.result" || first["ok"] != true || payload["stdout"] != "hi\n" {
		t.Fatalf("first result = %v", first)
	}
}

func TestServeStopsWhenIdle(t *testing.T) {
	r := newRunner(t)
	reason, err := r.Serve(context.Background(), make(chan Message), func([]byte) error { return nil }, 20*time.Millisecond)
	if err != nil || reason != "idle" {
		t.Fatalf("Serve = %q, %v; want idle", reason, err)
	}
}

func TestEveryMessageRestartsTheIdleClock(t *testing.T) {
	r := newRunner(t)
	msgs := make(chan Message)
	var order []string
	go func() {
		for i := 0; i < 4; i++ {
			time.Sleep(60 * time.Millisecond) // each gap is shorter than the idle time, together longer
			m, _ := message(t, action("control.ping", nil), &order)
			msgs <- m
		}
	}()
	start := time.Now()
	reason, _ := r.Serve(context.Background(), msgs, func([]byte) error { return nil }, 150*time.Millisecond)
	if reason != "idle" || time.Since(start) < 300*time.Millisecond {
		t.Fatalf("Serve = %q after %v; the pings should have kept it alive past 300ms", reason, time.Since(start))
	}
}

func TestServeEndsWhenTheQueueCloses(t *testing.T) {
	r := newRunner(t)
	msgs := make(chan Message)
	close(msgs)
	if reason, err := r.Serve(context.Background(), msgs, nil, time.Minute); reason != "closed" || err != nil {
		t.Fatalf("Serve = %q, %v; want closed", reason, err)
	}
}

func TestAFailedPublishRejectsTheMessageAndStops(t *testing.T) {
	r := newRunner(t)
	var order []string
	msgs := make(chan Message, 1)
	m, f := message(t, action("control.ping", nil), &order)
	msgs <- m
	_, err := r.Serve(context.Background(), msgs, func([]byte) error { return errors.New("channel closed") }, time.Minute)
	if err == nil || !f.nacked || f.acked {
		t.Fatalf("err %v, nacked %v, acked %v: want the error, nacked, not acked", err, f.nacked, f.acked)
	}
}

func TestTheEnvelope(t *testing.T) {
	r := newRunner(t)
	cases := []struct {
		body, kind string
		ok         bool
		stderr     string
	}{
		{action("control.ping", nil), "control.ping.result", true, ""},
		{action("no.such", nil), "no.such.result", false, "Unknown action kind: no.such"},
		{action("fs.read", map[string]any{}), "fs.read.result", false, "Exception: 'path'\n"},
		{action("fs.read", map[string]any{"path": "../x"}), "fs.read.result", false, "Exception: Path escapes workspace: ../x\n"},
		{`{"kind": "shell.exec", "payload": {"cmd": "exit 2"}}`, "shell.exec.result", false, ""},
	}
	for _, c := range cases {
		out, _ := r.Process([]byte(c.body))
		res := decode(t, out)
		payload := res["payload"].(map[string]any)
		if res["kind"] != c.kind || res["ok"] != c.ok || (c.stderr != "" && payload["stderr"] != c.stderr) {
			t.Errorf("%s -> %v", c.body, res)
		}
	}
	for _, body := range []string{"not json", `[1, 2]`, `"text"`, "\xff\xfe", `{"a": 1} {"b": 2}`} {
		if out, _ := r.Process([]byte(body)); out != nil {
			t.Errorf("%q: want it dropped, got %s", body, out)
		}
	}
}

func TestCommandsNeverSeeTheToken(t *testing.T) {
	t.Setenv("GITHUB_TOKEN", "secret-token")
	r := newRunner(t)
	out, _ := r.Process([]byte(action("shell.exec", map[string]any{"cmd": "env"})))
	if strings.Contains(string(out), "secret-token") {
		t.Fatal("the token reached a command's environment")
	}
}

func TestSymlinksCantLeaveTheWorkspace(t *testing.T) {
	r := newRunner(t)
	ws := r.cfg.Workspace
	if err := os.Symlink("/etc", filepath.Join(ws, "etc")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(ws, filepath.Join(ws, "self")); err != nil {
		t.Fatal(err)
	}
	for path, escapes := range map[string]bool{"etc/hostname": true, "/etc/passwd": true, "../x": true,
		"a/../../x": true, "self/x": false, "a/b/../c": false, ".": false} {
		_, err := r.resolve(path)
		if (err != nil) != escapes {
			t.Errorf("resolve(%q): err %v, want escape %v", path, err, escapes)
		}
	}
}

func TestPythonHelpers(t *testing.T) {
	if got := strings.Join(splitlines("a\r\nb\rc\nd\x0be f"), "|"); got != "a|b|c|d|e|f" {
		t.Errorf("splitlines = %q", got)
	}
	if got := strings.Join(lines("a\nb"), "|"); got != "a\n|b" {
		t.Errorf("lines = %q", got)
	}
	if got := capChars("ééé", 2); got != "éé" {
		t.Errorf("capChars = %q", got)
	}
	for in, want := range map[[2]int]string{{0, 0}: "0,0", {0, 1}: "1", {3, 7}: "4,4"} {
		if got := formatRange(in[0], in[1]); got != want {
			t.Errorf("formatRange%v = %s, want %s", in, got, want)
		}
	}
	if got := pyNumberG(30); got != "30" {
		t.Errorf("pyNumberG(30) = %s", got)
	}
	if got := pyNumberG(0.5); got != "0.5" {
		t.Errorf("pyNumberG(0.5) = %s", got)
	}
}
