package workspace

import (
	"bytes"
	"errors"
	"os"
	"strings"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

const scanLimit = 2 << 20

func lineText(raw []byte) string {
	return security.Clean(strings.TrimSuffix(strings.TrimPrefix(string(raw), "\ufeff"), "\r"))
}

// Keep incomplete lines for the next page, including split UTF-8 characters.
func block(f *os.File, at, budget int) ([]byte, bool, error) {
	info, err := f.Stat()
	if err != nil {
		return nil, false, protocol.ReadError
	}
	remaining := int(info.Size()) - at
	if remaining < 0 {
		return nil, false, protocol.BadCursor
	}
	buf := make([]byte, min(remaining, budget))
	if _, err = f.ReadAt(buf, int64(at)); err != nil {
		return nil, false, protocol.ReadError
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
		return nil, false, protocol.EncodingError
	}
	if bytes.IndexByte(buf, 0) >= 0 {
		return nil, false, protocol.Unsupported
	}
	return buf, more, nil
}

func (r *Reader) Text() (protocol.Object, error) {
	a := r.Args
	if !r.Allowed(a.Path, false, false) {
		return nil, security.Denied
	}
	if Format(a.Path) != "read_text" {
		return nil, protocol.Unsupported
	}
	if a.Count == 0 {
		a.Count = 120
	}
	if a.Count < 1 || a.Count > 120 {
		return nil, protocol.Invalid
	}
	f, err := security.OpenPath(a.Path, false)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	pos := *r.Position
	data, more, err := block(f, pos.Byte, scanLimit)
	if err != nil {
		return nil, err
	}
	left := r.Space()
	rows := []protocol.Object{}
	for len(data) > 0 {
		if len(rows) == a.Count || left < 100 {
			return protocol.Object{"data": rows, "position": pos}, nil
		}
		raw, rest, _ := bytes.Cut(data, []byte{'\n'})
		if pos.Line >= a.Start {
			line := lineText(raw)
			if pos.Offset > len(line) {
				return nil, protocol.BadCursor
			}
			chunk := protocol.Portion(line[pos.Offset:], left-80)
			item := protocol.Object{"line": pos.Line, "offset": pos.Offset, "text": chunk}
			rows = append(rows, item)
			left -= protocol.Size(item) + 1
			pos.Offset += len(chunk)
			if pos.Offset < len(line) {
				return protocol.Object{"data": rows, "position": pos}, nil
			}
		}
		pos.Byte += len(data) - len(rest)
		pos.Line++
		pos.Offset = 0
		data = rest
	}
	if more {
		return protocol.Object{"data": rows, "position": pos}, nil
	}
	return protocol.Object{"data": rows}, nil
}
