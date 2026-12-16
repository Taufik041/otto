package runner

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf8"
)

func (r *Runner) shellExec(p Payload) (Payload, error) {
	cmd, err := strArg(p, "cmd")
	if err != nil {
		return nil, err
	}
	timeout := 60.0
	if t, has := p["timeout"]; has {
		if timeout, err = pyFloat(t); err != nil {
			return nil, err
		}
	}
	return r.run(cmd, timeout)
}

// readText reads a file as UTF-8, byte for byte (no newline translation).
func readText(path string) (string, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return "", exception{osError(path, err)}
	}
	if !utf8.Valid(b) {
		return "", exception{decodeError(b)}
	}
	return string(b), nil
}

func ioError(path string, err error) Payload {
	return Payload{"exit_code": 1, "stdout": "", "stderr": fmt.Sprintf("cannot access %s: %s", path, err)}
}

func (r *Runner) fsRead(p Payload) (Payload, error) {
	pathArg, err := strArg(p, "path")
	if err != nil {
		return nil, err
	}
	path, err := r.resolve(pathArg)
	if err != nil {
		return nil, err
	}
	text, err := readText(path)
	if err != nil {
		return ioError(path, err), nil
	}

	startV, endV := p["start_line"], p["end_line"]
	var start, end int
	if startV == nil {
		total := strings.Count(text, "\n") // the same count as `wc -l`
		if total > 400 {
			return Payload{"exit_code": 1, "stdout": "",
				"stderr": fmt.Sprintf("%s has %d lines; pass start_line/end_line", path, total)}, nil
		}
		start, end = 1, total
		endV = end
	} else if start, err = pyInt(startV); err != nil {
		return nil, err
	}
	if truthy(endV) {
		if end, err = pyInt(endV); err != nil {
			return nil, err
		}
	} else {
		end = start + 200
	}
	if start < 1 {
		return Payload{"exit_code": 1, "stdout": "", "stderr": fmt.Sprintf("start_line must be >= 1, got %d", start)}, nil
	}
	// the same slice as `sed -n 'start,endp'` (just line `start` when end < start)
	all := lines(text)
	lo, hi := start-1, max(end, start)
	lo, hi = min(lo, len(all)), min(hi, len(all))
	return Payload{"exit_code": 0, "stdout": capChars(strings.Join(all[lo:hi], ""), CAP), "stderr": ""}, nil
}

func (r *Runner) fsWrite(p Payload) (Payload, error) {
	pathArg, err := strArg(p, "path")
	if err != nil {
		return nil, err
	}
	path, err := r.resolve(pathArg)
	if err != nil {
		return nil, err
	}
	content, err := strArg(p, "content")
	if err != nil {
		return nil, err
	}

	var oldSize int64
	if info, err := os.Stat(path); err == nil {
		oldSize = info.Size()
	}
	newSize := int64(len(content))
	var before *string
	if t, err := readText(path); err == nil {
		before = &t // otherwise a new file (or one we can't show): diffed as created
	}

	if oldSize > 0 && float64(newSize) < float64(oldSize)*0.5 {
		return Payload{"exit_code": 1, "stdout": "", "stderr": fmt.Sprintf(
			"refusing to write: %s is %d bytes and the new content is only %d. This looks like an "+
				"accidental truncation. Use fs_replace to modify an existing file.", path, oldSize, newSize)}, nil
	}

	if err := os.MkdirAll(filepath.Dir(path), 0o777); err != nil {
		return ioError(path, exception{osError(filepath.Dir(path), err)}), nil
	}
	if err := os.WriteFile(path, []byte(content), 0o666); err != nil {
		return ioError(path, exception{osError(path, err)}), nil
	}
	out := Payload{"exit_code": 0, "stdout": fmt.Sprintf("wrote %d bytes to %s", newSize, path), "stderr": "",
		"created": before == nil}
	for k, v := range r.diff(path, before, content) {
		out[k] = v
	}
	return out, nil
}

func (r *Runner) fsReplace(p Payload) (Payload, error) {
	pathArg, err := strArg(p, "path")
	if err != nil {
		return nil, err
	}
	path, err := r.resolve(pathArg)
	if err != nil {
		return nil, err
	}
	oldStr, err := strArg(p, "old_str")
	if err != nil {
		return nil, err
	}
	newStr, err := strArg(p, "new_str")
	if err != nil {
		return nil, err
	}
	content, err := readText(path)
	if err != nil {
		return ioError(path, err), nil
	}

	count := pyCount(content, oldStr)
	if count == 0 {
		return Payload{"exit_code": 1, "stdout": "", "stderr": fmt.Sprintf(
			"old_str not found in %s. It must match the file exactly, including whitespace and indentation.", path)}, nil
	}
	if count > 1 {
		return Payload{"exit_code": 1, "stdout": "", "stderr": fmt.Sprintf(
			"old_str appears %d times in %s; include surrounding lines to make it unique.", count, path)}, nil
	}
	updated := strings.Replace(content, oldStr, newStr, -1)
	if err := os.WriteFile(path, []byte(updated), 0o666); err != nil {
		return ioError(path, exception{osError(path, err)}), nil
	}
	out := Payload{"exit_code": 0, "stdout": "replaced 1 occurrence in " + path, "stderr": ""}
	for k, v := range r.diff(path, &content, updated) {
		out[k] = v
	}
	return out, nil
}

// pyCount is str.count: an empty needle matches between every character.
func pyCount(s, sub string) int {
	if sub == "" {
		return charLen(s) + 1
	}
	return strings.Count(s, sub)
}

func (r *Runner) codeSearch(p Payload) (Payload, error) {
	pattern, err := strArg(p, "pattern")
	if err != nil {
		return nil, err
	}
	res, err := r.runArgv([]string{"rg", "-n", "--", pattern}, 60, nil)
	if err != nil {
		return nil, err
	}
	if code(res) == 1 { // rg: no matches
		res["exit_code"] = 0
	}
	ls := splitlines(out(res))
	truncated := len(ls) > 50
	if truncated {
		ls = ls[:50]
	}
	text := strings.Join(ls, "\n")
	if truncated {
		text += "\n[... results truncated at 50 matches. This is NOT the total count. " +
			"Use shell_exec with `rg -c` to count matches.]"
	}
	return Payload{"exit_code": res["exit_code"], "stdout": text, "stderr": errs(res)}, nil
}
