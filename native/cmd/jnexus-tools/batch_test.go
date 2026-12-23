package main

import (
	"context"
	"os"
	"strings"
	"testing"

	"jnexus/internal/protocol"
)

func TestBatchScopeAndOrder(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("app/files", 0700); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"PO-1.txt", "PO-2.txt", "other.txt"} {
		if err := os.WriteFile("app/files/"+name, []byte(name), 0600); err != nil {
			t.Fatal(err)
		}
	}
	raw := `{"name":"read_batch","patterns":["/app/files/PO-*.txt"],"excluded":["/app/files/PO-2.txt"],"blocked":"/[.]",
 "args":{"items":[{"tool":"read_text","path":"/app/files/other.txt"},
 {"tool":"read_text","path":"/app/files/PO-1.txt"},
 {"tool":"inspect_file","path":"/app/files/PO-2.txt"},
 {"tool":"read_batch"},{"tool":"read_text","path":"/app/files/PO-1.txt"}]}}`
	out := respond(context.Background(), strings.NewReader(raw))
	rows := out["data"].([]protocol.Object)
	if len(rows) != 5 || rows[0]["error"] != "permission_denied" || rows[1]["ok"] != true || rows[2]["error"] != "permission_denied" || rows[3]["error"] != "invalid_arguments" || rows[4]["ok"] != true {
		t.Fatalf("unexpected results: %v", rows)
	}
}

func TestQueryRejectsUnscopedJoin(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("app/files", 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile("app/files/one.csv", []byte("id\n1\n"), 0600); err != nil {
		t.Fatal(err)
	}
	raw := `{"name":"query_data","files":["/app/files/one.csv"],"blocked":"/[.]",
 "args":{"source":"/app/files/one.csv","join":{"source":"/app/files/two.csv","left":"id","right":"id"}}}`
	out := respond(context.Background(), strings.NewReader(raw))
	if out["error"] != "permission_denied" {
		t.Fatalf("expected join denial, got %v", out)
	}
}
