package security

import (
	"errors"
	"os"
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
		if _, err := OpenPath(p, false); !errors.Is(err, Denied) {
			t.Errorf("expected denial of %s, got %v", p, err)
		}
	}
}
