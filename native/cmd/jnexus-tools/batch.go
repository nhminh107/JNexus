package main

import (
	"context"
	"encoding/json"
	"sync"

	"jnexus/internal/protocol"
)

func batch(ctx context.Context, r *protocol.Request) (protocol.Object, error) {
	items := r.Args.Items
	if len(items) < 1 || len(items) > 6 {
		return nil, protocol.Invalid
	}
	results := make([]protocol.Object, len(items))
	// Reserve room for one error per item, then divide the rest among reads.
	share := (protocol.OutputLimit - 512) / len(items)
	workers := make(chan struct{}, 2)
	var group sync.WaitGroup
	images := 0
	for i, raw := range items {
		var item struct {
			Tool string
			protocol.Args
		}
		results[i] = protocol.Object{"ok": false, "error": "invalid_arguments"}
		if json.Unmarshal(raw, &item) != nil {
			continue
		}
		switch item.Tool {
		case "read_text", "search_text", "read_pdf", "read_sheet", "view_image", "inspect_file", "glob", "list_dir":
		default:
			continue
		}
		if item.Tool == "view_image" || (item.Tool == "read_pdf" && item.Mode == "image") {
			images++
			if images > 2 {
				results[i]["error"] = "image_limit"
				continue
			}
		}
		budget := share - 200 - protocol.Size(item.Path)
		if budget < 128 {
			results[i]["error"] = "output_limit"
			continue
		}
		child := protocol.Request{Name: item.Tool, Args: item.Args, Scope: r.Scope, Budget: budget}
		workers <- struct{}{}
		group.Add(1)
		go func() {
			defer group.Done()
			defer func() { <-workers }()
			if ctx.Err() != nil {
				results[i]["error"] = "tool_timeout"
				return
			}
			results[i] = execute(ctx, &child)
		}()
	}
	group.Wait()
	// Bound encoded metadata separately from image bytes, even for malformed files.
	truncated := false
	remaining := 4 << 20
	for i, result := range results {
		image, _ := result["image"].(string)
		delete(result, "image")
		if protocol.Size(result) > share {
			results[i] = protocol.Object{"ok": false, "error": "output_limit"}
		} else if len(image) > remaining {
			results[i] = protocol.Object{"ok": false, "error": "image_limit"}
		} else if image != "" {
			result["image"] = image
			remaining -= len(image)
		}
		if result["truncated"] == true {
			truncated = true
		}
	}
	return protocol.Object{"data": results, "truncated": truncated}, nil
}
