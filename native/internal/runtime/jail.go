package runtime

import (
	"bytes"
	"debug/elf"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
	"jnexus/internal/workspace"
)

// Copy the image's trusted executables and their ELF dependencies. No mounts,
// shell-based dependency discovery or host hard links are needed.
type jail struct {
	root      string
	libraries map[string]bool
}

func (j jail) copyFile(src, dst string, mode fs.FileMode) error {
	if err := os.MkdirAll(filepath.Dir(j.root+dst), 0755); err != nil {
		return err
	}
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(j.root+dst, os.O_CREATE|os.O_EXCL|os.O_WRONLY, mode)
	if err != nil {
		return err
	}
	_, err = io.Copy(out, in)
	if e := out.Close(); err == nil {
		err = e
	}
	return err
}

func (j jail) binary(src, dst string) error {
	f, err := elf.Open(src)
	if err != nil {
		return err
	}
	libs, err := f.ImportedLibraries()
	f.Close()
	if err != nil {
		return err
	}
	const lib = "/lib/x86_64-linux-gnu/"
	for _, name := range libs {
		if j.libraries[name] {
			continue
		}
		if name != filepath.Base(name) {
			return unavailable
		}
		j.libraries[name] = true
		p := lib + name
		if _, err := os.Stat(p); err != nil {
			p = "/usr/local/lib/" + name
		}
		if err := j.binary(p, lib+name); err != nil {
			return err
		}
	}
	return j.copyFile(src, dst, 0555)
}

func (j jail) install(tool string) error {
	for _, d := range []string{"/app/output", "/work", "/dev"} {
		if err := os.MkdirAll(j.root+d, 0755); err != nil {
			return err
		}
	}
	if err := os.WriteFile(j.root+"/dev/null", nil, 0444); err != nil {
		return err
	}
	if err := j.copyFile("/proc/self/exe", "/bootstrap", 0555); err != nil {
		return err
	}
	const loader = "/lib64/ld-linux-x86-64.so.2"
	if err := j.copyFile(loader, loader, 0555); err != nil {
		return err
	}
	if tool == "bash" {
		for _, name := range strings.Fields("bash cat head tail wc grep cut sort uniq tr awk sed ls find diff stat printf env sleep seq yes paste basename dirname date od tee") {
			p := "/usr/bin/" + name
			if _, err := os.Stat(p); os.IsNotExist(err) && name != "bash" {
				continue
			}
			if err := j.binary(p, "/bin/"+name); err != nil {
				return err
			}
		}
		return nil
	}
	const python = "/usr/local/bin/python3"
	if err := j.binary(python, python); err != nil {
		return err
	}
	const stdlib = "/usr/local/lib/python3.12"
	return filepath.WalkDir(stdlib, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			switch d.Name() {
			case "site-packages", "__pycache__", "test", "tests", "tkinter", "idlelib", "ensurepip", "turtledemo":
				return filepath.SkipDir
			}
		} else if d.Type().IsRegular() {
			switch filepath.Ext(p) {
			case ".py":
				return j.copyFile(p, p, 0444)
			case ".so":
				return j.binary(p, p)
			}
		}
		return nil
	})
}

func (j jail) inputs(r *protocol.Request, work *os.File) error {
	count, total := 0, 0
	stage := func(p string) error {
		if !r.Allowed(p, false, false) || !r.SafeName(filepath.Base(p)) {
			return security.Denied
		}
		if workspace.Format(p) != "read_text" {
			return protocol.Unsupported
		}
		count++
		if count > 128 {
			return protocol.Oversized
		}
		file, err := security.OpenPath(p, false)
		if err != nil {
			return err
		}
		raw, err := limited(file, protocol.DocumentLimit-int64(total))
		file.Close()
		if err != nil {
			return err
		}
		total += len(raw)
		if !utf8.Valid(raw) || bytes.IndexByte(raw, 0) >= 0 {
			return protocol.EncodingError
		}
		if security.Clean(string(raw)) == "[REDACTED]" {
			var sanitized bytes.Buffer
			for line := range bytes.Lines(raw) {
				clean := security.Clean(string(line))
				sanitized.WriteString(clean)
				if clean == "[REDACTED]" && line[len(line)-1] == '\n' {
					sanitized.WriteByte('\n')
				}
			}
			raw = sanitized.Bytes()
		}
		if os.MkdirAll(filepath.Dir(j.root+p), 0755) != nil || os.WriteFile(j.root+p, raw, 0444) != nil {
			return unavailable
		}
		return nil
	}
	if r.Args.Inputs != nil {
		for _, p := range r.Args.Inputs {
			if err := stage(p); err != nil {
				return err
			}
		}
	} else {
		ws := workspace.Reader{Request: r}
		err := ws.WalkFiles(func(p string) error {
			if workspace.Format(p) != "read_text" {
				return nil
			}
			return stage(p)
		})
		if err != nil {
			return err
		}
	}
	names, err := work.Readdirnames(maxWorkFiles + 1)
	if err != nil && err != io.EOF {
		return security.Denied
	}
	if len(names) > maxWorkFiles {
		return protocol.Oversized
	}
	for _, name := range names {
		p := "/work/" + name
		if !targetAllowed(r, p) {
			return security.Denied
		}
		if p == r.Args.OutputPath {
			continue
		}
		data, err := readAt(work, name)
		if err != nil {
			return err
		}
		if os.WriteFile(j.root+p, data, 0444) != nil {
			return unavailable
		}
	}
	return nil
}
