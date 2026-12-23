package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"regexp"
	"strings"
	"time"
)

type object = map[string]any

type arguments struct {
	Path   string
	Offset int
	Limit  int
	Query  string
	Start  int `json:"start_line"`
	Count  int `json:"line_count"`
	Page   int
	Mode   string
	Sheet  string
	Range  string
	Crop   []int
}

type position struct{ File, Byte, Line, Offset int }

type request struct {
	Name                  string
	Args                  arguments
	Files, Dirs, Excluded []string
	Blocked               string
	Position              *position
	blocked               *regexp.Regexp
}

const outputLimit = 8192
const documentLimit = 16 << 20

var (
	denied        = errors.New("permission_denied")
	invalid       = errors.New("invalid_arguments")
	unsupported   = errors.New("unsupported_format")
	oversized     = errors.New("input_limit")
	encodingError = errors.New("encoding_error")
	readError     = errors.New("read_error")
	isDirectory   = errors.New("not_file")
	badCursor     = errors.New("invalid_cursor")
	outputError   = errors.New("output_limit")
)

func (r *request) run(ctx context.Context) (object, error) {
	var err error
	if r.Blocked == "" {
		return nil, invalid
	}
	r.blocked, err = regexp.Compile(r.Blocked)
	if err != nil || len(r.Args.Path) > 1024 {
		return nil, invalid
	}
	if r.Position == nil {
		r.Position = &position{Line: 1}
	}
	pos := r.Position
	if pos.Line <= 0 || pos.Byte < 0 || pos.File < 0 || pos.Offset < 0 {
		return nil, badCursor
	}
	switch r.Name {
	case "probe":
		return r.capabilities()
	case "list_dir":
		return r.list()
	case "read_text":
		return r.text()
	case "search_text":
		return r.search()
	case "read_pdf", "read_sheet", "view_image":
		if !r.allowed(r.Args.Path, false, false) {
			return nil, denied
		}
		if format(r.Args.Path) != r.Name {
			return nil, unsupported
		}
		f, err := openPath(r.Args.Path, false)
		if err != nil {
			return nil, err
		}
		defer f.Close()
		info, err := f.Stat()
		if err != nil {
			return nil, readError
		}
		if info.Size() > documentLimit {
			return nil, oversized
		}
		switch r.Name {
		case "read_pdf":
			return r.pdf(ctx, f)
		case "view_image":
			return r.image(f)
		default:
			return r.sheet(f, info.Size())
		}
	}
	return nil, denied
}

func encodedSize(v any) int { data, _ := json.Marshal(v); return len(data) }

func respond(ctx context.Context, input io.Reader) object {
	var r request
	if json.NewDecoder(io.LimitReader(input, 96<<10)).Decode(&r) != nil {
		return object{"ok": false, "error": "invalid_arguments"}
	}
	out, err := r.run(ctx)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			err = errors.New("not_found")
		}
		return object{"ok": false, "error": err.Error()}
	}
	out["ok"] = true
	out["source"] = r.Args.Path
	out["truncated"] = out["position"] != nil || out["next_offset"] != nil
	if out["image"] == nil && encodedSize(out) > outputLimit {
		return object{"ok": false, "error": "output_limit"}
	}
	return out
}

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 18*time.Second)
	defer cancel()
	var input io.Reader = os.Stdin
	if len(os.Args) == 2 {
		input = base64.NewDecoder(base64.StdEncoding, strings.NewReader(os.Args[1]))
	}
	data, err := json.Marshal(respond(ctx, input))
	if err != nil {
		fmt.Print(`{"ok":false,"error":"read_error"}`)
		return
	}
	os.Stdout.Write(data)
}
