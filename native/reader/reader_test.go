package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"strings"
	"testing"
)

func TestOpenPath(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("app/files", 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile("app/files/data.txt", []byte("sample"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("files", "app/link"); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink("data.txt", "app/files/alias"); err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{"/app/link/data.txt", "/app/files/../files/data.txt", "/app/files/alias", "/app//files/data.txt", "/etc/passwd"} {
		if _, err := openPath(p, false); !errors.Is(err, denied) {
			t.Errorf("expected denial of %s, got %v", p, err)
		}
	}
}

func TestTextPages(t *testing.T) {
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("app/files", 0700); err != nil {
		t.Fatal(err)
	}
	want := strings.Repeat("á🔎<&\"", 4000)
	if err := os.WriteFile("app/files/data.txt", []byte("first\n"+want+"\n"), 0600); err != nil {
		t.Fatal(err)
	}
	req := request{Name: "read_text", Dirs: []string{"/app/files"}, Blocked: `/[.]`, Args: arguments{Path: "/app/files/data.txt", Start: 2}}
	var got strings.Builder
	for {
		raw, err := json.Marshal(req)
		if err != nil {
			t.Fatal(err)
		}
		out := respond(context.Background(), strings.NewReader(string(raw)))
		if out["ok"] != true || encodedSize(out) > outputLimit {
			t.Fatalf("invalid reply: %v", out["error"])
		}
		for _, row := range out["data"].([]object) {
			if row["line"] != 2 || row["offset"] != got.Len() {
				t.Fatal("cursor mismatch")
			}
			got.WriteString(row["text"].(string))
		}
		if out["truncated"] == false {
			break
		}
		next := out["position"].(position)
		if next.Offset == 0 || (req.Position != nil && next.Offset <= req.Position.Offset) {
			t.Fatal("cursor did not advance")
		}
		req.Position = &next
	}
	if got.String() != want {
		t.Fatal("UTF-8 page reconstruction failed")
	}
}

func TestRangeLimits(t *testing.T) {
	for _, selection := range []string{"A0", "XFE1", "B2:A1", "A1048577", "A1:Z8", "A1:B1:C1"} {
		if _, err := (workbook{}).cells("id", selection); err != invalid {
			t.Errorf("expected rejection for %q", selection)
		}
	}
}
