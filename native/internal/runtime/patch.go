package runtime

import (
	"errors"
	"os"
	"strings"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

var invalidPatch = errors.New("invalid_patch")

func parsePatch(raw string) (string, string, []string, error) {
	raw = strings.ReplaceAll(raw, "\r\n", "\n")
	lines := strings.Split(strings.TrimSuffix(raw, "\n"), "\n")
	if len(lines) < 3 || len(raw) > 65536 || strings.ContainsAny(raw, "\x00\r") || lines[0] != "*** Begin Patch" || lines[len(lines)-1] != "*** End Patch" {
		return "", "", nil, invalidPatch
	}
	op, p, ok := strings.Cut(lines[1], " File: ")
	if !ok || (op != "*** Add" && op != "*** Update" && op != "*** Delete") {
		return "", "", nil, invalidPatch
	}
	return op[4:], p, lines[2 : len(lines)-1], nil
}

// Hunks match whole lines exactly once, in order, against the original file.
func transform(op string, body []string, t *targetFile) ([]byte, error) {
	if (op == "Add") == t.exists {
		return nil, conflict
	}
	if !utf8.Valid(t.original) || strings.ContainsRune(string(t.original), 0) {
		return nil, protocol.EncodingError
	}
	if op == "Delete" {
		if len(body) != 0 {
			return nil, invalidPatch
		}
		return nil, nil
	}
	if len(body) == 0 {
		return nil, invalidPatch
	}
	var out strings.Builder
	if op == "Add" {
		for _, line := range body {
			if !strings.HasPrefix(line, "+") {
				return nil, invalidPatch
			}
			out.WriteString(line[1:] + "\n")
		}
		return []byte(out.String()), nil
	}
	original := strings.ReplaceAll(string(t.original), "\r\n", "\n")
	remaining := "\n" + strings.TrimSuffix(original, "\n") + "\n"
	for h := 0; len(body) > 0; h++ {
		if h >= 32 || body[0] != "@@" {
			return nil, invalidPatch
		}
		body = body[1:]
		var before, after strings.Builder
		changed := false
		for len(body) > 0 && body[0] != "@@" {
			line := body[0]
			body = body[1:]
			if len(line) == 0 || !strings.ContainsRune(" +-", rune(line[0])) {
				return nil, invalidPatch
			}
			if line[0] != '+' {
				before.WriteString(line[1:] + "\n")
			}
			if line[0] != '-' {
				after.WriteString(line[1:] + "\n")
			}
			changed = changed || line[0] != ' '
		}
		if !changed || before.Len() == 0 || len(original) == 0 {
			return nil, invalidPatch
		}
		pattern := "\n" + before.String()
		i := strings.Index(remaining, pattern)
		if i < 0 || strings.Contains(remaining[i+1:], pattern) {
			return nil, conflict
		}
		out.WriteString(remaining[1 : i+1])
		out.WriteString(after.String())
		remaining = remaining[i+len(pattern)-1:]
	}
	out.WriteString(remaining[1:])
	result := out.String()
	if !strings.HasSuffix(original, "\n") {
		result = strings.TrimSuffix(result, "\n")
	}
	if strings.Contains(string(t.original), "\r\n") {
		result = strings.ReplaceAll(result, "\n", "\r\n")
	}
	if len(result) > maxFile {
		return nil, protocol.Oversized
	}
	return []byte(result), nil
}

func patch(r *protocol.Request, work *os.File) (protocol.Object, error) {
	op, p, body, err := parsePatch(r.Args.Patch)
	if err != nil {
		return nil, err
	}
	if op == "Delete" && !strings.HasPrefix(p, "/work/") {
		return nil, security.Denied
	}
	t, err := target(r, work, p)
	if err != nil {
		return nil, err
	}
	if t.dir != nil && t.dir != work {
		defer t.dir.Close()
	}
	result, err := transform(op, body, t)
	if err != nil {
		return nil, err
	}
	if !r.Args.DryRun {
		if err = t.publish(result, op == "Delete"); err != nil {
			return nil, err
		}
	}
	r.Args.Path = p
	return protocol.Object{"data": protocol.Object{"operation": op, "dry_run": r.Args.DryRun, "before_bytes": len(t.original), "after_bytes": len(result)}}, nil
}
