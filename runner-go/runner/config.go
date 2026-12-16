// Package runner is the sandbox side of Otto's bus: it takes actions off otto.<sid>.actions, runs
// them in the session's workspace, and publishes each result to otto.<sid>.results. It is a Go
// port of runner/ (Python); the two speak the same envelope and return the same payloads
// (tests/test_runner_go_parity.py runs both on the same actions and compares them).
package runner

import (
	"os"
	"strconv"
	"strings"
)

// Config is what the orchestrator puts in the sandbox pod's environment.
type Config struct {
	BusURL      string  // BUS_URL
	SessionID   string  // SESSION_ID
	Workspace   string  // OTTO_WORKSPACE: the cloned repo
	GitHubToken string  // GITHUB_TOKEN: short-lived installation token; never passed to commands
	RepoURL     string  // REPO_URL ("" when unknown)
	HasRepoURL  bool    // whether REPO_URL was set at all (Python's None)
	IdleMinutes float64 // SANDBOX_IDLE_MINUTES: exit after this long without an action
	GitHubAPI   string  // OTTO_GITHUB_API: the GitHub API base (tests point it at a fake)
}

// FromEnv reads the Config, with the same defaults as shared/config.py.
func FromEnv() Config {
	repo, hasRepo := os.LookupEnv("REPO_URL")
	idle := 30.0
	if v := strings.TrimSpace(os.Getenv("SANDBOX_IDLE_MINUTES")); v != "" {
		if f, err := strconv.ParseFloat(v, 64); err == nil {
			idle = f
		}
	}
	return Config{
		BusURL:      envOr("BUS_URL", "amqp://guest:guest@localhost/"),
		SessionID:   envOr("SESSION_ID", "s1"),
		Workspace:   envOr("OTTO_WORKSPACE", "/workspace"),
		GitHubToken: os.Getenv("GITHUB_TOKEN"),
		RepoURL:     repo,
		HasRepoURL:  hasRepo,
		IdleMinutes: idle,
		GitHubAPI:   envOr("OTTO_GITHUB_API", "https://api.github.com"),
	}
}

func envOr(name, def string) string {
	if v, ok := os.LookupEnv(name); ok {
		return v
	}
	return def
}

// ActionsQueue and ResultsQueue are the session's two queues (shared/bus.py).
func ActionsQueue(sid string) string { return "otto." + sid + ".actions" }
func ResultsQueue(sid string) string { return "otto." + sid + ".results" }
