package runner

import (
	"fmt"
	"path/filepath"
	"strings"

	"github.com/pmezard/go-difflib/difflib"
)

// unifiedDiff is Python's difflib.unified_diff(a, b, fromfile, tofile, n=3) with lineterm "\n"
// and no dates. go-difflib's SequenceMatcher is a port of Python's (autojunk included), so the
// hunks are the same; the formatting is reproduced here line for line.
func unifiedDiff(a, b []string, fromfile, tofile string, n int) []string {
	var out []string
	m := difflib.NewMatcher(a, b)
	for i, group := range m.GetGroupedOpCodes(n) {
		if i == 0 {
			out = append(out, "--- "+fromfile+"\n", "+++ "+tofile+"\n")
		}
		first, last := group[0], group[len(group)-1]
		out = append(out, fmt.Sprintf("@@ -%s +%s @@\n", formatRange(first.I1, last.I2), formatRange(first.J1, last.J2)))
		for _, op := range group {
			if op.Tag == 'e' {
				for _, line := range a[op.I1:op.I2] {
					out = append(out, " "+line)
				}
				continue
			}
			if op.Tag == 'r' || op.Tag == 'd' {
				for _, line := range a[op.I1:op.I2] {
					out = append(out, "-"+line)
				}
			}
			if op.Tag == 'r' || op.Tag == 'i' {
				for _, line := range b[op.J1:op.J2] {
					out = append(out, "+"+line)
				}
			}
		}
	}
	return out
}

// formatRange is difflib's _format_range_unified.
func formatRange(start, stop int) string {
	beginning, length := start+1, stop-start
	if length == 1 {
		return fmt.Sprint(beginning)
	}
	if length == 0 {
		beginning--
	}
	return fmt.Sprintf("%d,%d", beginning, length)
}

// diff is one file's change for the UI: a unified diff (3 lines of context, paths relative to
// the workspace, git-style "\ No newline" markers) and its line counts. The counts cover the
// whole change; the text is capped at CAP characters on a line boundary.
func (r *Runner) diff(full string, before *string, after string) Payload {
	rel, err := filepath.Rel(realpath(r.cfg.Workspace), full)
	if err != nil {
		rel = full
	}
	old := []string{}
	from := "/dev/null"
	if before != nil {
		old = lines(*before)
		from = "a/" + rel
	}
	var outLines []string
	added, removed := 0, 0
	for _, line := range unifiedDiff(old, lines(after), from, "b/"+rel, 3) {
		switch {
		case strings.HasPrefix(line, "+") && !strings.HasPrefix(line, "+++"):
			added++
		case strings.HasPrefix(line, "-") && !strings.HasPrefix(line, "---"):
			removed++
		}
		if strings.HasPrefix(line, "---") || strings.HasPrefix(line, "+++") {
			line = pyRstrip(line) + "\n"
		}
		if !strings.HasSuffix(line, "\n") {
			line += "\n\\ No newline at end of file\n"
		}
		outLines = append(outLines, line)
	}
	var text strings.Builder
	size, truncated := 0, false
	for _, line := range outLines {
		n := charLen(line)
		if size+n > CAP {
			truncated = true
			break
		}
		text.WriteString(line)
		size += n
	}
	res := Payload{"diff": text.String(), "added": added, "removed": removed}
	if truncated {
		res["diff_truncated"] = true
	}
	return res
}
