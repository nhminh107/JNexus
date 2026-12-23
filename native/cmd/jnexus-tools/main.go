package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"time"

	"jnexus/internal/data"
	"jnexus/internal/document"
	"jnexus/internal/interaction"
	"jnexus/internal/protocol"
	execution "jnexus/internal/runtime"
	"jnexus/internal/security"
	"jnexus/internal/workspace"
)

func run(ctx context.Context, r *protocol.Request) (protocol.Object, error) {
	if err := r.Prepare(); err != nil {
		return nil, err
	}
	if len(r.Args.Path) > 1024 {
		return nil, protocol.Invalid
	}
	if r.Position == nil {
		r.Position = &protocol.Position{Line: 1}
	}
	pos := r.Position
	if pos.Line <= 0 || pos.Byte < 0 || pos.File < 0 || pos.Offset < 0 {
		return nil, protocol.BadCursor
	}
	ws := workspace.Reader{Request: r}
	switch r.Name {
	case "query_data":
		if r.Args.Source != "" {
			if r.Args.Path != "" {
				return nil, protocol.Invalid
			}
			r.Args.Path = r.Args.Source
		}
		return data.Query(r)
	case "read_batch":
		return batch(ctx, r)
	case "probe":
		names := []string{}
		if len(r.Files)+len(r.Dirs)+len(r.Patterns) > 0 {
			out, err := ws.Capabilities()
			if err != nil {
				return nil, err
			}
			names = out["data"].([]string)
		}
		names = append(names, execution.Capabilities(r)...)
		names = append(names, interaction.Capabilities(r)...)
		names = append(names, execution.ArtifactTools(r)...)
		return protocol.Object{"data": names}, nil
	case "web", "computer":
		return interaction.Run(ctx, r)
	case "file_ops", "write_sheet", "verify_output":
		return execution.Artifact(r)
	case "bash", "execute_code", "apply_patch":
		return execution.Run(ctx, r)
	case "glob":
		return ws.Glob()
	case "list_dir":
		return ws.List()
	case "read_text":
		return ws.Text()
	case "search_text":
		return ws.Search()
	case "read_pdf", "read_sheet", "view_image", "inspect_file":
		if !r.Allowed(r.Args.Path, false, false) {
			return nil, security.Denied
		}
		if r.Name != "inspect_file" && workspace.Format(r.Args.Path) != r.Name {
			return nil, protocol.Unsupported
		}
		f, err := security.OpenPath(r.Args.Path, false)
		if err != nil {
			return nil, err
		}
		defer f.Close()
		info, err := f.Stat()
		if err != nil {
			return nil, protocol.ReadError
		}
		if info.Size() > protocol.DocumentLimit {
			return nil, protocol.Oversized
		}
		switch r.Name {
		case "inspect_file":
			return document.Inspect(ctx, r, f, info.Size())
		case "read_pdf":
			return document.PDF(r, ctx, f)
		case "view_image":
			return document.Image(r, f)
		default:
			return document.Sheet(r, f, info.Size())
		}
	}
	return nil, security.Denied
}

func respond(ctx context.Context, input io.Reader) protocol.Object {
	var r protocol.Request
	if json.NewDecoder(io.LimitReader(input, 96<<10)).Decode(&r) != nil {
		return protocol.Object{"ok": false, "error": "invalid_arguments"}
	}
	return execute(ctx, &r)
}

func execute(ctx context.Context, r *protocol.Request) protocol.Object {
	out, err := run(ctx, r)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			err = errors.New("not_found")
		}
		return protocol.Object{"ok": false, "error": err.Error()}
	}
	if out["ok"] == nil {
		out["ok"] = true
	}
	if r.Name != "read_batch" {
		out["source"] = r.Args.Path
	}
	out["truncated"] = out["truncated"] == true || out["position"] != nil || out["next_offset"] != nil
	if r.Name != "read_batch" && out["image"] == nil && protocol.Size(out) > protocol.OutputLimit {
		return protocol.Object{"ok": false, "error": "output_limit"}
	}
	return out
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "--sandbox-worker" {
		execution.Bootstrap()
		return
	}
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
