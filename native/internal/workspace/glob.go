package workspace

import (
	"path"
	"strings"

	"jnexus/internal/protocol"
)

// Match the basename for recursive searches and the relative path for patterns
// such as orders/*.pdf. A leading **/ also includes files at the root.
func (r *Reader) Glob() (protocol.Object, error) {
	a := r.Args
	pattern := a.Pattern
	if strings.HasPrefix(pattern, "**/") {
		a.Recursive = true
		pattern = pattern[3:]
	}
	if pattern == "" || strings.ContainsAny(pattern, "\\\x00") || strings.Contains(pattern, "**") {
		return nil, protocol.Invalid
	}
	for _, part := range strings.Split(pattern, "/") {
		if part == "" || part == "." || part == ".." {
			return nil, protocol.Invalid
		}
	}
	if _, err := path.Match(pattern, ""); err != nil {
		return nil, protocol.Invalid
	}
	limit := a.Limit
	if limit == 0 {
		limit = 50
	}
	if limit < 1 || limit > 50 || a.Offset < 0 {
		return nil, protocol.Invalid
	}
	index, left := 0, r.Space()
	paths := []string{}
	visit := func(p string) error {
		candidate := strings.TrimPrefix(p, a.Path+"/")
		if !strings.Contains(pattern, "/") {
			candidate = path.Base(p)
		}
		match, err := path.Match(pattern, candidate)
		if err != nil {
			return protocol.Invalid
		}
		if !match {
			return nil
		}
		if index >= a.Offset {
			left -= protocol.Size(p) + 1
			if len(paths) >= limit || left < 0 {
				if len(paths) == 0 {
					return protocol.OutputError
				}
				return stopWalk
			}
			paths = append(paths, p)
		}
		index++
		return nil
	}
	depth := strings.Count(pattern, "/")
	if depth > 32 {
		return nil, protocol.Invalid
	}
	if a.Recursive {
		depth = 32
	}
	err := r.walk(a.Path, depth, visit)
	out := protocol.Object{"data": paths}
	if err == stopWalk {
		out["next_offset"] = index
	} else if err != nil {
		return nil, err
	}
	return out, nil
}
