package runner

import (
	"encoding/base64"
	"strconv"
	"strings"
)

// gitStatus is `git status`, plus what the brain's end-of-turn finish needs: dirty (uncommitted
// changes), ahead (commits not on the upstream, or not on origin/<base> before the first push),
// work (the branch's commits not on origin/<base>) and base. ahead/work are null if git can't tell.
func (r *Runner) gitStatus(Payload) (Payload, error) {
	res := r.git("status")
	if code(res) != 0 {
		return res, nil
	}
	base := r.defaultBranch()
	against := "origin/" + base
	if up := r.git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"); code(up) == 0 {
		against = pyStrip(out(up))
	}
	res["dirty"] = pyStrip(out(r.git("status", "--porcelain"))) != ""
	res["ahead"] = r.count(against + "..HEAD")
	res["work"] = r.count("origin/" + base + "..HEAD")
	res["base"] = base
	return res, nil
}

func (r *Runner) count(revs string) any {
	res := r.git("rev-list", "--count", revs)
	s := pyStrip(out(res))
	if code(res) != 0 || !isDigits(s) {
		return nil
	}
	n, err := strconv.Atoi(s)
	if err != nil {
		return nil
	}
	return n
}

func (r *Runner) gitDiff(Payload) (Payload, error) { return r.git("diff"), nil }

func (r *Runner) gitCommit(p Payload) (Payload, error) {
	add := r.git("add", "-A")
	if code(add) != 0 {
		return add, nil
	}
	msg, err := strArg(p, "message")
	if err != nil {
		return nil, err
	}
	// the sandbox's entrypoint sets the repo's identity; fall back to Otto elsewhere
	identity := []string{}
	for _, k := range []string{"name", "email"} {
		if code(r.git("config", "--local", "--get", "user."+k)) != 0 {
			identity = []string{"-c", "user.email=otto@local", "-c", "user.name=Otto"}
			break
		}
	}
	commit := r.git(append(identity, "commit", "-m", msg)...)
	commit["stdout"] = capChars(out(add)+out(commit), CAP)
	commit["stderr"] = capChars(errs(add)+errs(commit), CAP)
	return commit, nil
}

func (r *Runner) currentBranch() (string, bool) {
	res := r.git("symbolic-ref", "--short", "-q", "HEAD")
	if code(res) != 0 {
		return "", false
	}
	return pyStrip(out(res)), true
}

func (r *Runner) defaultBranch() string {
	res := r.git("symbolic-ref", "refs/remotes/origin/HEAD")
	ref := pyStrip(out(res))
	if code(res) == 0 && ref != "" {
		return strings.TrimPrefix(ref, "refs/remotes/origin/")
	}
	return "main"
}

// scrub replaces each secret in the result's strings.
func scrub(p Payload, secrets ...string) Payload {
	out := Payload{}
	for k, v := range p {
		if s, isStr := v.(string); isStr {
			for _, secret := range secrets {
				if secret != "" {
					s = strings.ReplaceAll(s, secret, "[REDACTED]")
				}
			}
			v = s
		}
		out[k] = v
	}
	return out
}

func (r *Runner) gitPush(Payload) (Payload, error) {
	branch, onBranch := r.currentBranch()
	if !onBranch {
		return Payload{"exit_code": 1, "stdout": "", "branch": nil,
			"stderr": "not on a branch (detached HEAD); check out a branch before pushing"}, nil
	}
	token := r.cfg.GitHubToken
	if token == "" {
		return Payload{"exit_code": 1, "stdout": "", "branch": branch,
			"stderr": "cannot push: no GITHUB_TOKEN in the sandbox (the orchestrator injects one " +
				"when the GitHub App is configured)"}, nil
	}
	// the token rides on this one command's argv; it never lands in .git/config or the remote URL
	basic := base64.StdEncoding.EncodeToString([]byte("x-access-token:" + token))
	res, err := r.runArgv([]string{"git", "-c", "http.extraheader=AUTHORIZATION: basic " + basic,
		"push", "-u", "origin", branch}, 120, map[string]string{"GIT_TERMINAL_PROMPT": "0"})
	if err != nil {
		return nil, exception{strings.ReplaceAll(strings.ReplaceAll(err.Error(), token, "[REDACTED]"), basic, "[REDACTED]")}
	}
	res = scrub(res, token, basic)
	res["branch"] = branch
	if code(res) == 0 {
		if head := r.git("rev-parse", "HEAD"); code(head) == 0 {
			res["sha"] = pyStrip(out(head)) // the commit CI runs on (shared/ci.py)
		}
		base := r.defaultBranch()
		res["base"] = base
		if stat := r.diffstat(base); stat != nil {
			res["diffstat"] = stat
		}
	}
	return res, nil
}

// diffstat is what the branch changes against origin/<base> (binary files count as files with no
// lines); nil if git can't tell.
func (r *Runner) diffstat(base string) Payload {
	res := r.git("diff", "--numstat", "origin/"+base+"...HEAD")
	if code(res) != 0 {
		return nil
	}
	files, additions, deletions := 0, 0, 0
	for _, line := range splitlines(out(res)) {
		parts := strings.Split(line, "\t")
		if len(parts) < 3 {
			continue
		}
		files++
		if isDigits(parts[0]) {
			n, _ := strconv.Atoi(parts[0])
			additions += n
		}
		if isDigits(parts[1]) {
			n, _ := strconv.Atoi(parts[1])
			deletions += n
		}
	}
	return Payload{"files": files, "additions": additions, "deletions": deletions}
}
