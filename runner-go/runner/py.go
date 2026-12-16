package runner

// Small helpers that reproduce Python's behaviour where it shows in results: str(), splitlines(),
// strip(), slicing by characters, int(), and OSError's message.

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"math"
	"strconv"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"
)

// CAP is the most characters of output a result carries (runner/handlers.py).
const CAP = 10_000

// capChars is s[:n] in Python: n characters, not bytes.
func capChars(s string, n int) string {
	if len(s) <= n { // fewer bytes than n: certainly fewer characters
		return s
	}
	i := 0
	for pos := range s {
		if i == n {
			return s[:pos]
		}
		i++
	}
	return s
}

func charLen(s string) int { return utf8.RuneCountInString(s) }

// pyStr is str(v) for a JSON value.
func pyStr(v any) string {
	switch x := v.(type) {
	case nil:
		return "None"
	case bool:
		if x {
			return "True"
		}
		return "False"
	case string:
		return x
	case json.Number:
		return x.String()
	default:
		b, _ := json.Marshal(x)
		return string(b)
	}
}

// pyRepr is repr(s) for a string: single quotes, unless it holds one and no double quote.
func pyRepr(s string) string {
	q := byte('\'')
	if strings.Contains(s, "'") && !strings.Contains(s, "\"") {
		q = '"'
	}
	var b strings.Builder
	b.WriteByte(q)
	for _, r := range s {
		switch {
		case r == '\\':
			b.WriteString(`\\`)
		case r == rune(q):
			b.WriteByte('\\')
			b.WriteRune(r)
		case r == '\n':
			b.WriteString(`\n`)
		case r == '\r':
			b.WriteString(`\r`)
		case r == '\t':
			b.WriteString(`\t`)
		case r < 0x20 || r == 0x7f:
			fmt.Fprintf(&b, `\x%02x`, r)
		default:
			b.WriteRune(r)
		}
	}
	b.WriteByte(q)
	return b.String()
}

// pyStrip is str.strip(): whitespace off both ends.
func pyStrip(s string) string { return strings.TrimFunc(s, unicode.IsSpace) }

// pyRstrip is str.rstrip().
func pyRstrip(s string) string { return strings.TrimRightFunc(s, unicode.IsSpace) }

// isDigits is str.isdigit() for the ASCII digits git prints.
func isDigits(s string) bool {
	if s == "" {
		return false
	}
	for _, r := range s {
		if !unicode.IsDigit(r) {
			return false
		}
	}
	return true
}

// splitlines is str.splitlines(): every line boundary Python knows, without the boundaries.
func splitlines(s string) []string {
	var out []string
	start := 0
	for i := 0; i < len(s); {
		r, size := utf8.DecodeRuneInString(s[i:])
		switch r {
		case '\r':
			out = append(out, s[start:i])
			if i+1 < len(s) && s[i+1] == '\n' {
				size = 2
			}
			start = i + size
		case '\n', '\v', '\f', 0x1c, 0x1d, 0x1e, 0x85, 0x2028, 0x2029:
			out = append(out, s[start:i])
			start = i + size
		}
		i += size
	}
	if start < len(s) {
		out = append(out, s[start:])
	}
	return out
}

// lines splits on "\n" only, keeping it, like sed and wc do (runner/handlers.py _lines).
func lines(text string) []string {
	parts := strings.Split(text, "\n")
	out := make([]string, 0, len(parts))
	for _, p := range parts[:len(parts)-1] {
		out = append(out, p+"\n")
	}
	if last := parts[len(parts)-1]; last != "" {
		out = append(out, last)
	}
	return out
}

// pyInt is int(v) for a JSON value: numbers truncate, strings must be whole numbers.
func pyInt(v any) (int, error) {
	switch x := v.(type) {
	case json.Number:
		if i, err := strconv.Atoi(x.String()); err == nil {
			return i, nil
		}
		f, err := x.Float64()
		if err != nil {
			return 0, raise("invalid number %s", x)
		}
		return int(math.Trunc(f)), nil
	case float64:
		return int(math.Trunc(x)), nil
	case int:
		return x, nil
	case bool:
		if x {
			return 1, nil
		}
		return 0, nil
	case string:
		i, err := strconv.Atoi(strings.ReplaceAll(pyStrip(x), "_", ""))
		if err != nil {
			return 0, raise("invalid literal for int() with base 10: %s", pyRepr(x))
		}
		return i, nil
	}
	return 0, raise("int() argument must be a string or a number, not %s", pyStr(v))
}

// pyFloat reads a timeout: a number, or a string holding one.
func pyFloat(v any) (float64, error) {
	switch x := v.(type) {
	case json.Number:
		return x.Float64()
	case float64:
		return x, nil
	case int:
		return float64(x), nil
	case string:
		f, err := strconv.ParseFloat(pyStrip(x), 64)
		if err != nil {
			return 0, raise("could not convert string to float: %s", pyRepr(x))
		}
		return f, nil
	}
	return 0, raise("timeout must be a number, not %s", pyStr(v))
}

// truthy is Python's truth test for a JSON value.
func truthy(v any) bool {
	switch x := v.(type) {
	case nil:
		return false
	case bool:
		return x
	case string:
		return x != ""
	case json.Number:
		f, err := x.Float64()
		return err != nil || f != 0
	case float64:
		return x != 0
	case int:
		return x != 0
	case map[string]any:
		return len(x) > 0
	case []any:
		return len(x) > 0
	}
	return true
}

// strArg is payload[name] as a string (KeyError when missing, like Python).
func strArg(p Payload, name string) (string, error) {
	v, has := p[name]
	if !has {
		return "", keyError(name)
	}
	s, isStr := v.(string)
	if !isStr {
		return "", raise("%s must be a string, got %s", name, pyStr(v))
	}
	return s, nil
}

var strerror = map[syscall.Errno]string{
	syscall.ENOENT:       "No such file or directory",
	syscall.EACCES:       "Permission denied",
	syscall.EISDIR:       "Is a directory",
	syscall.ENOTDIR:      "Not a directory",
	syscall.EEXIST:       "File exists",
	syscall.ENOSPC:       "No space left on device",
	syscall.EROFS:        "Read-only file system",
	syscall.ENAMETOOLONG: "File name too long",
	syscall.ELOOP:        "Too many levels of symbolic links",
	syscall.EPERM:        "Operation not permitted",
}

// osError is str(OSError) for a failed file operation on path: "[Errno 2] No such file or
// directory: '/workspace/x'".
func osError(path string, err error) string {
	var errno syscall.Errno
	if errors.As(err, &errno) {
		msg, known := strerror[errno]
		if !known {
			msg = errno.Error()
			if msg != "" {
				msg = strings.ToUpper(msg[:1]) + msg[1:]
			}
		}
		return fmt.Sprintf("[Errno %d] %s: %s", int(errno), msg, pyRepr(path))
	}
	var pe *fs.PathError
	if errors.As(err, &pe) {
		return fmt.Sprintf("%s: %s", pe.Err, pyRepr(path))
	}
	return err.Error()
}

// decodeError is str(UnicodeDecodeError) for a file that isn't valid UTF-8.
func decodeError(b []byte) string {
	for i := 0; i < len(b); {
		r, size := utf8.DecodeRune(b[i:])
		if r != utf8.RuneError || size > 1 {
			i += size
			continue
		}
		c := b[i]
		reason := "invalid continuation byte"
		switch {
		case c < 0xC2 || c > 0xF4:
			reason = "invalid start byte"
		case !utf8.FullRune(b[i:]):
			reason = "unexpected end of data"
		}
		return fmt.Sprintf("'utf-8' codec can't decode byte 0x%02x in position %d: %s", c, i, reason)
	}
	return "'utf-8' codec can't decode"
}
