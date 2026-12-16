package runner

import (
	"os"
	"path/filepath"
	"strings"
)

// realpath is Python's os.path.realpath (non-strict): symlinks resolved component by component,
// ".." applied to the resolved path so far, and missing components kept as they are.
func realpath(path string) string {
	if !filepath.IsAbs(path) {
		if wd, err := os.Getwd(); err == nil {
			path = filepath.Join(wd, path)
		}
	}
	resolved, _ := resolveFrom("/", path, 0)
	return resolved
}

func resolveFrom(base, rest string, depth int) (string, bool) {
	path := base
	for _, name := range strings.Split(rest, "/") {
		switch name {
		case "", ".":
			continue
		case "..":
			path = filepath.Dir(path)
			continue
		}
		next := filepath.Join(path, name)
		info, err := os.Lstat(next)
		if err != nil || info.Mode()&os.ModeSymlink == 0 {
			path = next
			continue
		}
		if depth > 40 { // a loop: leave the rest unresolved, as Python does
			path = next
			continue
		}
		target, err := os.Readlink(next)
		if err != nil {
			path = next
			continue
		}
		if filepath.IsAbs(target) {
			path, _ = resolveFrom("/", target, depth+1)
		} else {
			path, _ = resolveFrom(path, target, depth+1)
		}
	}
	return path, true
}

// resolve maps a model-given path into the workspace, refusing anything that escapes it (after
// symlinks: a link to /etc is outside).
func (r *Runner) resolve(path string) (string, error) {
	ws := realpath(r.cfg.Workspace)
	joined := path
	if !filepath.IsAbs(path) {
		joined = ws + "/" + path
	}
	full := realpath(joined)
	inside := full == ws || strings.HasPrefix(full, strings.TrimSuffix(ws, "/")+"/")
	if !inside {
		return "", raise("Path escapes workspace: %s", path)
	}
	return full, nil
}
