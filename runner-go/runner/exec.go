package runner

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// secretEnv never reaches a command: git.push passes the token per command instead.
var secretEnv = map[string]bool{"GITHUB_TOKEN": true}

func childEnv(extra map[string]string) []string {
	var env []string
	for _, kv := range os.Environ() {
		name, _, _ := strings.Cut(kv, "=")
		if secretEnv[name] || extra[name] != "" {
			continue
		}
		env = append(env, kv)
	}
	for k, v := range extra {
		env = append(env, k+"="+v)
	}
	return env
}

// timedOut is Python's subprocess.TimeoutExpired.
func timedOut(cmd string, seconds float64) error {
	return raise("Command %s timed out after %s seconds", pyRepr(cmd), pyNumber(seconds))
}

func pyNumber(f float64) string {
	if f == float64(int64(f)) {
		return strconv.FormatInt(int64(f), 10)
	}
	return strconv.FormatFloat(f, 'g', -1, 64)
}

// execute runs c with a timeout and returns its exit code (Python's returncode: -N when a
// signal N killed it), stdout and stderr, decoded like subprocess's text mode.
func execute(c *exec.Cmd, timeout float64, label string) (int, string, string, error) {
	var stdout, stderr bytes.Buffer
	c.Stdout, c.Stderr = &stdout, &stderr
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true} // so a timeout kills the whole group
	if err := c.Start(); err != nil {
		return 0, "", "", err
	}
	done := make(chan error, 1)
	go func() { done <- c.Wait() }()
	var err error
	select {
	case err = <-done:
	case <-time.After(time.Duration(timeout * float64(time.Second))):
		_ = syscall.Kill(-c.Process.Pid, syscall.SIGKILL)
		<-done
		return 0, "", "", timedOut(label, timeout)
	}
	code := 0
	if err != nil {
		var exitErr *exec.ExitError
		if !errors.As(err, &exitErr) {
			return 0, "", "", err
		}
		code = exitErr.ExitCode()
		if ws, isWS := exitErr.Sys().(syscall.WaitStatus); isWS && ws.Signaled() {
			code = -int(ws.Signal())
		}
	}
	return code, text(stdout.Bytes()), text(stderr.Bytes()), nil
}

// text decodes command output like subprocess's text mode: UTF-8, universal newlines.
func text(b []byte) string {
	s := strings.ToValidUTF8(string(b), "�")
	s = strings.ReplaceAll(s, "\r\n", "\n")
	return strings.ReplaceAll(s, "\r", "\n")
}

func result(code int, stdout, stderr string) Payload {
	return Payload{"exit_code": code, "stdout": capChars(stdout, CAP), "stderr": capChars(stderr, CAP)}
}

// run is shell.exec's command: through /bin/sh on purpose, in the workspace.
func (r *Runner) run(cmd string, timeout float64) (Payload, error) {
	c := exec.Command("/bin/sh", "-c", cmd)
	c.Dir = r.cfg.Workspace
	c.Env = childEnv(nil)
	code, out, errOut, err := execute(c, timeout, cmd)
	if err != nil {
		var ex exception
		if errors.As(err, &ex) {
			return nil, err
		}
		return nil, raise("%s", osError(r.cfg.Workspace, err))
	}
	return result(code, out, errOut), nil
}

// runArgv runs a program without a shell: model text arrives as separate arguments, never
// interpolated. A missing program is exit code 127, as in a shell.
func (r *Runner) runArgv(argv []string, timeout float64, env map[string]string) (Payload, error) {
	path, err := exec.LookPath(argv[0])
	if err != nil {
		return result(127, "", fmt.Sprintf("[Errno 2] No such file or directory: %s", pyRepr(argv[0]))), nil
	}
	c := exec.Command(path, argv[1:]...)
	c.Args[0] = argv[0]
	c.Dir = r.cfg.Workspace
	c.Env = childEnv(env)
	c.Stdin = nil // /dev/null: rg would otherwise search an inherited stdin pipe
	code, out, errOut, err := execute(c, timeout, strings.Join(argv, " "))
	if err != nil {
		var ex exception
		if errors.As(err, &ex) {
			return nil, err
		}
		return result(127, "", osError(argv[0], err)), nil
	}
	return result(code, out, errOut), nil
}

func (r *Runner) git(args ...string) Payload {
	p, err := r.runArgv(append([]string{"git"}, args...), 60, nil)
	if err != nil {
		return result(1, "", err.Error())
	}
	return p
}

func out(p Payload) string  { s, _ := p["stdout"].(string); return s }
func errs(p Payload) string { s, _ := p["stderr"].(string); return s }
func code(p Payload) int    { c, _ := p["exit_code"].(int); return c }
