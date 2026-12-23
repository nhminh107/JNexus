package runtime

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"io"
	"io/fs"
	"jnexus/internal/workspace"
	"path"
	"regexp"
	"strings"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

// Extract a single authorized member into memory. Archive paths never become
// destination paths and links are never materialized.
func extract(r *protocol.Request, raw []byte) ([]byte, error) {
	a := r.Args
	name := a.Member
	if !fs.ValidPath(name) || len(name) > 1024 || strings.Contains(name, "\\") {
		return nil, security.Denied
	}
	for _, component := range strings.Split(name, "/") {
		if strings.HasPrefix(component, ".") || !r.SafeName(component) {
			return nil, security.Denied
		}
	}
	var data []byte
	read := func(rd io.Reader) error {
		if data != nil {
			return conflict
		}
		b, err := io.ReadAll(io.LimitReader(rd, maxFile+1))
		if err != nil {
			return protocol.ReadError
		}
		if len(b) > maxFile {
			return protocol.Oversized
		}
		data = b
		return nil
	}
	lower := strings.ToLower(a.Source)
	if strings.HasSuffix(lower, ".zip") {
		z, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
		if err != nil {
			return nil, protocol.Unsupported
		}
		if len(z.File) > 2048 {
			return nil, protocol.Oversized
		}
		for _, m := range z.File {
			if m.Name != name {
				continue
			}
			if !m.Mode().IsRegular() {
				return nil, security.Denied
			}
			f, err := m.Open()
			if err != nil {
				return nil, protocol.ReadError
			}
			err = read(f)
			f.Close()
			if err != nil {
				return nil, err
			}
		}
	} else {
		var rd io.Reader = bytes.NewReader(raw)
		if strings.HasSuffix(lower, ".gz") || strings.HasSuffix(lower, ".tgz") {
			gz, err := gzip.NewReader(rd)
			if err != nil {
				return nil, protocol.Unsupported
			}
			defer gz.Close()
			rd = gz
		}
		if strings.HasSuffix(lower, ".gz") && !strings.HasSuffix(lower, ".tar.gz") {
			if name != strings.TrimSuffix(path.Base(a.Source), ".gz") {
				return nil, protocol.Invalid
			}
			if err := read(rd); err != nil {
				return nil, err
			}
		} else {
			bound := &io.LimitedReader{R: rd, N: 32 << 20}
			tr := tar.NewReader(bound)
			for count := 0; ; count++ {
				h, err := tr.Next()
				if bound.N <= 0 || count > 2048 {
					return nil, protocol.Oversized
				}
				if err == io.EOF {
					break
				}
				if err != nil {
					return nil, protocol.ReadError
				}
				if strings.TrimPrefix(h.Name, "./") != name {
					continue
				}
				if h.Typeflag != tar.TypeReg {
					return nil, security.Denied
				}
				if err := read(tr); err != nil {
					return nil, err
				}
			}
			if _, err := io.Copy(io.Discard, bound); err != nil || bound.N <= 0 {
				return nil, protocol.ReadError
			}
		}
	}
	if data == nil {
		return nil, fs.ErrNotExist
	}
	return data, nil
}

var rotated = regexp.MustCompile(`[.]log[.][0-9]+$`)

func readMember(r *protocol.Request, raw []byte) (protocol.Object, error) {
	name := r.Args.Member
	if rotated.MatchString(r.Args.Source) && name == "" {
		name = path.Base(r.Args.Source)
	} else {
		var err error
		raw, err = extract(r, raw)
		if err != nil {
			return nil, err
		}
	}
	if !rotated.MatchString(name) && workspace.Format(name) != "read_text" {
		return nil, protocol.Unsupported
	}
	if !utf8.Valid(raw) || bytes.IndexByte(raw, 0) >= 0 {
		return nil, protocol.EncodingError
	}
	var text strings.Builder
	for line := range bytes.Lines(raw) {
		clean := security.Clean(string(line))
		text.WriteString(clean)
		if clean == "[REDACTED]" && line[len(line)-1] == '\n' {
			text.WriteByte('\n')
		}
	}
	s := text.String()
	off := r.Position.Offset
	if off < 0 || off > len(s) || protocol.Boundary(s, off) != off {
		return nil, protocol.BadCursor
	}
	chunk := protocol.Portion(s[off:], r.Space())
	out := protocol.Object{"data": chunk}
	if off+len(chunk) < len(s) {
		out["position"] = protocol.Position{Line: 1, Offset: off + len(chunk)}
	}
	return out, nil
}
