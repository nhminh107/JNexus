package runtime

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

func fixture(t *testing.T) (*protocol.Request, *os.File) {
	t.Helper()
	t.Chdir(t.TempDir())
	if err := os.MkdirAll("app/files", 0755); err != nil {
		t.Fatal(err)
	}
	work, err := os.Open(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { work.Close() })
	r := &protocol.Request{RuntimeID: strings.Repeat("a", 32), Outputs: []string{"/app/output/result.txt"}}
	r.Blocked = `(?i)(?:^|/)(?:[.]|credentials[.])`
	r.Dirs = []string{"/app/files"}
	r.Excluded = []string{"/app/files/private.txt"}
	if err := r.Prepare(); err != nil {
		t.Fatal(err)
	}
	return r, work
}

func TestNoFallback(t *testing.T) {
	r, _ := fixture(t)
	if names := Capabilities(r); len(names) > 0 {
		t.Fatal(names)
	}
	for _, r.Name = range []string{"bash", "execute_code", "apply_patch"} {
		if _, err := Run(context.Background(), r); err != unavailable {
			t.Fatal(err)
		}
	}
}

func TestPatch(t *testing.T) {
	r, work := fixture(t)
	run := func(body string) error {
		r.Args.Patch = "*** Begin Patch\n*** " + body + "\n*** End Patch"
		_, err := patch(r, work)
		return err
	}
	check := func(s string) {
		b, err := readAt(work, "a.txt")
		if err != nil || string(b) != s {
			t.Fatalf("got %q %v", b, err)
		}
	}
	r.Args.DryRun = true
	if err := run("Add File: /app/output/result.txt\n+hi"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat("app/output"); !os.IsNotExist(err) {
		t.Fatal("dry run created output")
	}
	r.Args.DryRun = false
	if err := run("Add File: /work/a.txt\n+one\n+two\n+three\n+two"); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		body string
		want error
	}{
		{"Add File: /work/a.txt\n+replace", conflict},
		{"Update File: /work/a.txt\n@@\n-two\n+2", conflict},
		{"Update File: /work/a.txt\n@@\n-one\n+1\n@@\n-missing", conflict},
		{"Add File: /work/b.txt\n+data\n*** Delete File: /work/a.txt", invalidPatch},
		{"Delete File: /app/output/result.txt", security.Denied},
	} {
		if err := run(tc.body); err != tc.want {
			t.Errorf("%s got %v", tc.body, err)
		}
		check("one\ntwo\nthree\ntwo\n")
	}
	if err := run("Update File: /work/a.txt\n@@\n-one\n+1\n two\n@@\n-three\n+3"); err != nil {
		t.Fatal(err)
	}
	check("1\ntwo\n3\ntwo\n")
	if err := run("Delete File: /work/a.txt"); err != nil {
		t.Fatal(err)
	}
	if _, err := readAt(work, "a.txt"); !os.IsNotExist(err) {
		t.Fatal(err)
	}
}

func TestTargets(t *testing.T) {
	r, work := fixture(t)
	for _, p := range []string{"../a", "/app/files/a", "/work/.env", "/work/../escape", "/app/output/ungranted", "/work//a", "/work/credentials.json", "/work/a/b"} {
		if _, err := target(r, work, p); err != security.Denied {
			t.Errorf("%s: %v", p, err)
		}
	}
	if err := os.Symlink("files", "app/output"); err != nil {
		t.Fatal(err)
	}
	if _, err := target(r, work, r.Outputs[0]); err != security.Denied {
		t.Fatal(err)
	}
	if err := os.Remove("app/output"); err != nil {
		t.Fatal(err)
	}
	f, err := target(r, work, r.Outputs[0])
	if err != nil {
		t.Fatal(err)
	}
	if err := f.publish([]byte("first"), false); err != nil {
		t.Fatal(err)
	}
	f, err = target(r, work, r.Outputs[0])
	if err != nil {
		t.Fatal(err)
	}
	defer f.dir.Close()
	if err := os.WriteFile("app/output/result.txt", []byte("external"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := f.publish([]byte("second"), false); err != conflict {
		t.Fatal(err)
	}
	if err := os.Link("app/output/result.txt", work.Name()+"/a"); err != nil {
		t.Fatal(err)
	}
	if _, err := target(r, work, "/work/a"); err != security.Denied {
		t.Fatal(err)
	}
	if err := os.Symlink("a", work.Name()+"/link"); err != nil {
		t.Fatal(err)
	}
	if _, err := target(r, work, "/work/link"); err != security.Denied {
		t.Fatal(err)
	}
}

func TestStaging(t *testing.T) {
	r, work := fixture(t)
	for _, name := range []string{"safe.txt", "private.txt", "credentials.json", "extra.txt"} {
		if err := os.WriteFile("app/files/"+name, []byte("Cookie: marker\nok"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink("private.txt", "app/files/link.txt"); err != nil {
		t.Fatal(err)
	}
	j := jail{root: t.TempDir()}
	for _, p := range []string{"private.txt", "credentials.json", "link.txt", "../evil.txt"} {
		r.Args.Inputs = []string{"/app/files/" + p}
		if err := j.inputs(r, work); !errors.Is(err, security.Denied) {
			t.Errorf("staged %s: %v", p, err)
		}
	}
	r.Args.Inputs = []string{"/app/files/safe.txt"}
	if err := j.inputs(r, work); err != nil {
		t.Fatal(err)
	}
	files, err := os.ReadDir(j.root + "/app/files")
	if err != nil || len(files) != 1 {
		t.Fatal(files, err)
	}
	b, err := os.ReadFile(j.root + "/app/files/safe.txt")
	if err != nil || string(b) != "[REDACTED]\nok" {
		t.Fatal(string(b), err)
	}
}

func TestCapture(t *testing.T) {
	var c capture
	p := []byte(strings.Repeat("<đ>", 20000))
	if n, err := c.Write(p); err != nil || n != len(p) {
		t.Fatal(n, err)
	}
	s := c.text()
	if !c.truncated || protocol.Size(s) > 3200 || !utf8.ValidString(s) {
		t.Fatal("bad output cap")
	}
	var d capture
	d.Write([]byte("Cookie: marker"))
	if d.text() != "[REDACTED]" {
		t.Fatal("unfiltered output")
	}
}
