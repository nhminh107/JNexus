package main

import (
	"context"
	"encoding/json"
	"os"
	"strings"
	"testing"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

func TestTextPages(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("app/files", 0700); err != nil {
		t.Fatal(err)
	}
	want := strings.Repeat("á🔎<&\"", 4000)
	if err := os.WriteFile("app/files/data.txt", []byte("first\n"+want+"\n"), 0600); err != nil {
		t.Fatal(err)
	}
	req := protocol.Request{Name: "read_text", Scope: security.Scope{Dirs: []string{"/app/files"}, Blocked: `/[.]`}, Args: protocol.Args{Path: "/app/files/data.txt", Start: 2}}
	var got strings.Builder
	for {
		raw, err := json.Marshal(req)
		if err != nil {
			t.Fatal(err)
		}
		out := respond(context.Background(), strings.NewReader(string(raw)))
		if out["ok"] != true || protocol.Size(out) > protocol.OutputLimit {
			t.Fatalf("invalid reply: %v", out["error"])
		}
		for _, row := range out["data"].([]protocol.Object) {
			if row["line"] != 2 || row["offset"] != got.Len() {
				t.Fatal("cursor mismatch")
			}
			got.WriteString(row["text"].(string))
		}
		if out["truncated"] == false {
			break
		}
		next := out["position"].(protocol.Position)
		if next.Offset == 0 || (req.Position != nil && next.Offset <= req.Position.Offset) {
			t.Fatal("cursor did not advance")
		}
		req.Position = &next
	}
	if got.String() != want {
		t.Fatal("UTF-8 page reconstruction failed")
	}
}
