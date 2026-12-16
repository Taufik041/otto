package runner

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
)

// https://[creds@]github.com/owner/repo[.git][/], git@github.com:owner/repo[.git],
// ssh://git@github.com/owner/repo (shared/github.py)
var repoURL = regexp.MustCompile(`^(?:https?://(?:[^@/]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)` +
	`(?P<owner>[A-Za-z0-9-]+)/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?/?$`)

func parseRepo(raw string) (string, string, bool) {
	m := repoURL.FindStringSubmatch(pyStrip(raw))
	if m == nil {
		return "", "", false
	}
	return m[1], m[2], true
}

func errorResult(stderr string) Payload {
	return Payload{"exit_code": 1, "stdout": "", "stderr": stderr}
}

// apiError is "GitHub API 422: Validation Failed; A pull request already exists for ...".
type apiError struct {
	status int
	body   []byte
}

func (e *apiError) Error() string {
	var data map[string]any
	_ = json.Unmarshal(e.body, &data)
	msg, _ := data["message"].(string)
	if msg == "" {
		msg = http.StatusText(e.status)
	}
	parts := []string{msg}
	if list, isList := data["errors"].([]any); isList {
		for _, item := range list {
			if m, isMap := item.(map[string]any); isMap {
				s, _ := m["message"].(string)
				if s == "" {
					s, _ = m["code"].(string)
				}
				if s != "" {
					parts = append(parts, s)
				}
			}
		}
	}
	nonEmpty := parts[:0]
	for _, p := range parts {
		if p != "" {
			nonEmpty = append(nonEmpty, p)
		}
	}
	return fmt.Sprintf("GitHub API %d: %s", e.status, strings.Join(nonEmpty, "; "))
}

var githubClient = &http.Client{Timeout: 30 * time.Second}

func (r *Runner) github(method, path string, body any, into any) error {
	var reader io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return err
		}
		reader = bytes.NewReader(b)
	}
	req, err := http.NewRequest(method, r.cfg.GitHubAPI+path, reader)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+r.cfg.GitHubToken)
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", "2022-11-28")
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "otto")
	resp, err := githubClient.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		return err
	}
	if resp.StatusCode >= 300 {
		return &apiError{status: resp.StatusCode, body: data}
	}
	if len(data) == 0 {
		data = []byte("null")
	}
	return json.Unmarshal(data, into)
}

func (r *Runner) gitOpenPR(p Payload) (Payload, error) {
	token := r.cfg.GitHubToken
	if token == "" {
		return errorResult("cannot open a PR: no GITHUB_TOKEN in the sandbox (the orchestrator injects one " +
			"when the GitHub App is configured)"), nil
	}
	owner, repo, isRepo := parseRepo(r.cfg.RepoURL)
	if !isRepo {
		shown := "None"
		if r.cfg.HasRepoURL {
			shown = pyRepr(r.cfg.RepoURL)
		}
		return errorResult("cannot open a PR: not a GitHub repo URL: " + shown), nil
	}
	branch, onBranch := r.currentBranch()
	if !onBranch {
		return errorResult("not on a branch (detached HEAD); check out and push a branch first"), nil
	}
	base := r.defaultBranch()
	if b, has := p["base"]; has && truthy(b) {
		base = pyStr(b)
	}
	title, err := strArg(p, "title")
	if err != nil {
		return nil, err
	}
	prBody := ""
	if b, has := p["body"]; has {
		prBody = pyStr(b)
	}
	pulls := fmt.Sprintf("/repos/%s/%s/pulls", owner, repo)

	var pr map[string]any
	err = r.github("POST", pulls, map[string]any{"title": title, "body": prBody, "head": branch, "base": base}, &pr)
	if apiErr, isAPI := err.(*apiError); isAPI {
		msg := apiErr.Error()
		if apiErr.status != 422 || !strings.Contains(msg, "already exists") {
			return scrub(errorResult(msg), token), nil
		}
		// a PR from this branch is already open (e.g. on resume): hand that one back
		query := url.Values{"head": {owner + ":" + branch}, "state": {"open"}}
		var prs []map[string]any
		if err = r.github("GET", pulls+"?"+query.Encode(), nil, &prs); err == nil {
			if len(prs) == 0 {
				return scrub(errorResult(msg), token), nil
			}
			pr = prs[0]
		}
	}
	if err != nil {
		if apiErr, isAPI := err.(*apiError); isAPI {
			return scrub(errorResult(apiErr.Error()), token), nil
		}
		return scrub(errorResult("GitHub API request failed: "+err.Error()), token), nil
	}

	htmlURL, _ := pr["html_url"].(string)
	prTitle := title
	if t, isStr := pr["title"].(string); isStr && t != "" {
		prTitle = t
	}
	return Payload{"exit_code": 0, "stdout": htmlURL, "stderr": "",
		"number": pr["number"], "html_url": htmlURL, "title": prTitle, "base": base}, nil
}
