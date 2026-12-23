package workspace

import (
	"bytes"
	"strings"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

type searchPage struct {
	query                      []byte
	rows                       []protocol.Object
	pos                        protocol.Position
	index, files, budget, left int
}

func (s *searchPage) scan(p string) error {
	if Format(p) != "read_text" {
		return nil
	}
	s.index++
	if s.index <= s.pos.File {
		return nil
	}
	if s.files == 100 || s.budget == 0 {
		return stopWalk
	}
	s.files++
	f, err := security.OpenPath(p, false)
	if err != nil {
		return err
	}
	defer f.Close()
	buf, more, err := block(f, s.pos.Byte, s.budget)
	if err != nil {
		return err
	}
	s.budget -= len(buf)
	for len(buf) > 0 {
		hit := bytes.Index(buf, s.query)
		if hit < 0 {
			s.pos.Line += bytes.Count(buf, []byte{'\n'})
			s.pos.Byte += len(buf)
			break
		}
		start := bytes.LastIndexByte(buf[:hit], '\n') + 1
		s.pos.Line += bytes.Count(buf[:start], []byte{'\n'})
		s.pos.Byte += start
		raw, rest, _ := bytes.Cut(buf[start:], []byte{'\n'})
		line := lineText(raw)
		if match := strings.Index(line, string(s.query)); match >= 0 {
			from := protocol.Boundary(line, max(0, match-60))
			to := protocol.Boundary(line, min(len(line), from+1200))
			item := protocol.Object{"path": p, "line": s.pos.Line, "text": line[from:to]}
			s.left -= protocol.Size(item) + 1
			if len(s.rows) == 20 || s.left < 0 {
				if len(s.rows) == 0 {
					return protocol.OutputError
				}
				return stopWalk
			}
			s.rows = append(s.rows, item)
		}
		s.pos.Byte += len(buf) - start - len(rest)
		s.pos.Line++
		buf = rest
	}
	if more {
		return stopWalk
	}
	s.pos = protocol.Position{File: s.index, Line: 1}
	return nil
}

func (r *Reader) Search() (protocol.Object, error) {
	p := r.Args.Path
	if !r.Allowed(p, false, false) {
		return nil, security.Denied
	}
	if r.Args.Query == "" || strings.ContainsAny(r.Args.Query, "\r\n\x00") {
		return nil, protocol.Invalid
	}
	page := searchPage{query: []byte(r.Args.Query), rows: []protocol.Object{}, pos: *r.Position, budget: scanLimit, left: r.Space()}
	f, err := security.OpenPath(p, false)
	switch err {
	case security.IsDirectory:
		if !r.Allowed(p, true, false) {
			return nil, security.Denied
		}
		err = r.walk(p, 32, page.scan)
	case nil:
		f.Close()
		if Format(p) != "read_text" {
			return nil, protocol.Unsupported
		}
		err = page.scan(p)
	}
	if err == stopWalk {
		return protocol.Object{"data": page.rows, "position": page.pos}, nil
	}
	if err != nil {
		return nil, err
	}
	return protocol.Object{"data": page.rows}, nil
}
