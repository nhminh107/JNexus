package runtime

import (
	"bytes"
	"crypto/sha256"
	"encoding/csv"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"slices"
	"strings"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

var mismatch = errors.New("verification_failed")

func outputAllowed(r *protocol.Request, p string, folder bool) bool {
	if !strings.HasPrefix(p, "/app/output/") || path.Clean(p) != p || len(p) > 1024 {
		return false
	}
	for _, part := range strings.Split(p[len("/app/output/"):], "/") {
		if !r.SafeName(part) || strings.HasPrefix(part, ".") {
			return false
		}
	}
	for _, denied := range r.DeniedOutputs {
		match, _ := path.Match(denied, p)
		if match || p == denied || strings.HasPrefix(p, denied+"/") {
			return false
		}
	}
	if !folder && slices.Contains(r.Outputs, p) {
		return true
	}
	for _, root := range r.OutputDirs {
		if path.Dir(root) == "/app/output" && ((folder && root == p) || strings.HasPrefix(p, root+"/")) {
			return true
		}
	}
	return false
}

func openOutputFolder(p string, create bool) (*os.File, error) {
	dir, err := outputDir(create)
	if err != nil {
		return nil, err
	}
	if p == "/app/output" {
		return dir, nil
	}
	for _, part := range strings.Split(strings.TrimPrefix(p, "/app/output/"), "/") {
		next, e := directory(dir, part, create)
		dir.Close()
		if e != nil {
			return nil, e
		}
		dir = next
	}
	return dir, nil
}

func sourceBytes(r *protocol.Request, p string) ([]byte, error) {
	if !r.Allowed(p, false, false) {
		return nil, security.Denied
	}
	f, err := security.OpenPath(p, false)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return limited(f, protocol.DocumentLimit)
}

func digest(data []byte) string { return fmt.Sprintf("%x", sha256.Sum256(data)) }

func Artifact(r *protocol.Request) (protocol.Object, error) {
	a := r.Args
	if r.Name == "verify_output" {
		return verify(r)
	}
	if r.Name == "file_ops" && (a.Operation == "sha256" || a.Operation == "read_member") {
		raw, err := sourceBytes(r, a.Source)
		if err != nil {
			return nil, err
		}
		r.Args.Path = a.Source
		if a.Operation == "read_member" {
			return readMember(r, raw)
		}
		return protocol.Object{"data": protocol.Object{"sha256": digest(raw), "bytes": len(raw)}}, nil
	}
	folder := r.Name == "file_ops" && a.Operation == "mkdir"
	if !outputAllowed(r, a.OutputPath, folder) {
		return nil, security.Denied
	}
	r.Args.Path = a.OutputPath
	if folder {
		dir, err := openOutputFolder(a.OutputPath, true)
		if err != nil {
			return nil, err
		}
		dir.Close()
		return protocol.Object{"data": protocol.Object{"directory": a.OutputPath}}, nil
	}
	// Snapshot before processing. Create missing parents only after the input passes.
	target := targetFile{name: path.Base(a.OutputPath)}
	parent := path.Dir(a.OutputPath)
	dir, err := openOutputFolder(parent, false)
	if err == nil {
		defer dir.Close()
		target.dir = dir
		target.original, err = readAt(dir, target.name)
		target.exists = err == nil
	}
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return nil, err
	}
	var raw []byte
	if a.Source != "" {
		raw, err = sourceBytes(r, a.Source)
		if err != nil {
			return nil, err
		}
	} else if r.Name == "file_ops" {
		return nil, protocol.Invalid
	}
	if a.SHA256 != "" && !strings.EqualFold(a.SHA256, digest(raw)) {
		return nil, mismatch
	}
	switch r.Name {
	case "write_sheet":
		raw, err = editSheet(a, raw)
	case "file_ops":
		switch a.Operation {
		case "copy":
		case "extract":
			raw, err = extract(r, raw)
		default:
			return nil, protocol.Invalid
		}
	default:
		return nil, security.Denied
	}
	if err != nil {
		return nil, err
	}
	if len(raw) > maxFile {
		return nil, protocol.Oversized
	}
	if target.dir == nil {
		dir, err = openOutputFolder(parent, true)
		if err != nil {
			return nil, err
		}
		defer dir.Close()
		target.dir = dir
	}
	if err := target.publish(raw, false); err != nil {
		return nil, err
	}
	return protocol.Object{"data": protocol.Object{"bytes": len(raw), "sha256": digest(raw)}}, nil
}

func verify(r *protocol.Request) (protocol.Object, error) {
	a := r.Args
	if !outputAllowed(r, a.Path, false) {
		return nil, security.Denied
	}
	dir, err := openOutputFolder(path.Dir(a.Path), false)
	if err != nil {
		return nil, err
	}
	defer dir.Close()
	b, err := readAt(dir, path.Base(a.Path))
	if err != nil {
		return nil, err
	}
	sum := digest(b)
	if len(b) == 0 || (a.SHA256 != "" && !strings.EqualFold(a.SHA256, sum)) {
		return nil, mismatch
	}
	meta := protocol.Object{"sha256": sum, "bytes": len(b)}
	ext := strings.ToLower(path.Ext(a.Path))
	if (len(a.Keys) > 0 && ext != ".json") || ((a.Rows != nil || len(a.Columns) > 0) && ext != ".csv") || ((len(a.Sheets) > 0 || a.Sheet != "" || len(a.Updates) > 0) && ext != ".xlsx") {
		return nil, protocol.Invalid
	}
	switch ext {
	case ".json":
		if !utf8.Valid(b) || !json.Valid(b) {
			return nil, mismatch
		}
		if len(a.Keys) > 0 {
			var data map[string]json.RawMessage
			if json.Unmarshal(b, &data) != nil {
				return nil, mismatch
			}
			for _, key := range a.Keys {
				if _, ok := data[key]; !ok {
					return nil, mismatch
				}
			}
		}
	case ".csv":
		if !utf8.Valid(b) {
			return nil, mismatch
		}
		rd := csv.NewReader(bytes.NewReader(bytes.TrimPrefix(b, []byte("\xef\xbb\xbf"))))
		if a.Delimiter != "" {
			if !slices.Contains([]string{",", ";", "\t"}, a.Delimiter) {
				return nil, protocol.Invalid
			}
			rd.Comma = rune(a.Delimiter[0])
		}
		header, err := rd.Read()
		if err != nil || (len(a.Columns) > 0 && !slices.Equal(a.Columns, header)) {
			return nil, mismatch
		}
		rows := 0
		for {
			_, err := rd.Read()
			if err == io.EOF {
				break
			}
			if err != nil {
				return nil, mismatch
			}
			rows++
		}
		if a.Rows != nil && *a.Rows != rows {
			return nil, mismatch
		}
		meta["rows"] = rows
	case ".xlsx":
		if err := checkSheet(a, b); err != nil {
			return nil, err
		}
	case ".txt":
		if !utf8.Valid(b) {
			return nil, mismatch
		}
	}
	return protocol.Object{"data": meta}, nil
}

func ArtifactTools(r *protocol.Request) []string {
	var names []string
	if len(r.Outputs)+len(r.OutputDirs) > 0 {
		names = append(names, "verify_output")
		if len(r.Files)+len(r.Dirs)+len(r.Patterns) > 0 {
			names = append(names, "file_ops")
		}
		for _, p := range r.Outputs {
			if path.Ext(p) == ".xlsx" {
				names = append(names, "write_sheet")
				break
			}
		}
	}
	return names
}
