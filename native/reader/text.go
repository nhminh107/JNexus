package main

import (
	"bytes"
	"errors"
	"os"
	"regexp"
	"strings"
	"unicode/utf8"
)

const scanLimit = 2 << 20

var sensitive = regexp.MustCompile(`(?i)(authorization|cookie|password|secret|api[_-]?key|access[_-]?token|session|token)\s*["']?\s*[:=]|-----BEGIN .*PRIVATE KEY-----|Bearer\s+\S+`)

func clean(text string) string {
	if sensitive.MatchString(text) {
		return "[REDACTED]"
	}
	return text
}

func lineText(raw []byte) string {
	return clean(strings.TrimSuffix(strings.TrimPrefix(string(raw), "\ufeff"), "\r"))
}

func boundary(text string, n int) int {
	for n > 0 && n < len(text) && !utf8.RuneStart(text[n]) {
		n--
	}
	return n
}

// A page must fit after JSON escaping, even for quotes and control characters.
func portion(text string, limit int) string {
	n := boundary(text, min(len(text), limit))
	for n > 0 && encodedSize(text[:n]) > limit {
		n = boundary(text, n/2)
	}
	return text[:n]
}

// Keep incomplete lines for the next page, including split UTF-8 characters.
func block(f *os.File, at, budget int) ([]byte, bool, error) {
	info, err := f.Stat()
	if err != nil {
		return nil, false, readError
	}
	remaining := int(info.Size()) - at
	if remaining < 0 {
		return nil, false, badCursor
	}
	buf := make([]byte, min(remaining, budget))
	if _, err = f.ReadAt(buf, int64(at)); err != nil {
		return nil, false, readError
	}
	more := remaining > len(buf)
	if more {
		end := bytes.LastIndexByte(buf, '\n') + 1
		if end == 0 && budget == scanLimit {
			return nil, false, errors.New("line_too_long")
		}
		buf = buf[:end]
	}
	if !utf8.Valid(buf) {
		return nil, false, encodingError
	}
	if bytes.IndexByte(buf, 0) >= 0 {
		return nil, false, unsupported
	}
	return buf, more, nil
}

func (r *request) text() (object, error) {
	a := r.Args
	if !r.allowed(a.Path, false, false) {
		return nil, denied
	}
	if format(a.Path) != "read_text" {
		return nil, unsupported
	}
	if a.Count == 0 {
		a.Count = 120
	}
	if a.Count < 1 || a.Count > 120 {
		return nil, invalid
	}
	f, err := openPath(a.Path, false)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	pos := *r.Position
	data, more, err := block(f, pos.Byte, scanLimit)
	if err != nil {
		return nil, err
	}
	left := r.space()
	rows := []object{}
	for len(data) > 0 {
		if len(rows) == a.Count || left < 100 {
			return object{"data": rows, "position": pos}, nil
		}
		raw, rest, _ := bytes.Cut(data, []byte{'\n'})
		if pos.Line >= a.Start {
			line := lineText(raw)
			if pos.Offset > len(line) {
				return nil, badCursor
			}
			chunk := portion(line[pos.Offset:], left-80)
			item := object{"line": pos.Line, "offset": pos.Offset, "text": chunk}
			rows = append(rows, item)
			left -= encodedSize(item) + 1
			pos.Offset += len(chunk)
			if pos.Offset < len(line) {
				return object{"data": rows, "position": pos}, nil
			}
		}
		pos.Byte += len(data) - len(rest)
		pos.Line++
		pos.Offset = 0
		data = rest
	}
	if more {
		return object{"data": rows, "position": pos}, nil
	}
	return object{"data": rows}, nil
}

type searchPage struct {
	query                      []byte
	rows                       []object
	pos                        position
	index, files, budget, left int
}

func (s *searchPage) scan(p string) error {
	if format(p) != "read_text" {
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
	f, err := openPath(p, false)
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
			from := boundary(line, max(0, match-60))
			to := boundary(line, min(len(line), from+1200))
			item := object{"path": p, "line": s.pos.Line, "text": line[from:to]}
			s.left -= encodedSize(item) + 1
			if len(s.rows) == 20 || s.left < 0 {
				if len(s.rows) == 0 {
					return outputError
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
	s.pos = position{File: s.index, Line: 1}
	return nil
}

func (r *request) search() (object, error) {
	p := r.Args.Path
	if !r.allowed(p, false, false) {
		return nil, denied
	}
	if r.Args.Query == "" || strings.ContainsAny(r.Args.Query, "\r\n\x00") {
		return nil, invalid
	}
	page := searchPage{query: []byte(r.Args.Query), rows: []object{}, pos: *r.Position, budget: scanLimit, left: r.space()}
	f, err := openPath(p, false)
	switch err {
	case isDirectory:
		if !r.allowed(p, true, false) {
			return nil, denied
		}
		err = r.walk(p, 0, page.scan)
	case nil:
		f.Close()
		if format(p) != "read_text" {
			return nil, unsupported
		}
		err = page.scan(p)
	}
	if err == stopWalk {
		return object{"data": page.rows, "position": page.pos}, nil
	}
	if err != nil {
		return nil, err
	}
	return object{"data": page.rows}, nil
}
