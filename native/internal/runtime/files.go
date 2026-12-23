package runtime

import (
	"bytes"
	"errors"
	"io"
	"os"
	"path"
	"regexp"
	"strconv"
	"strings"
	"syscall"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

const maxFile = 4 << 20
const maxWorkFiles = 16

var sessionID = regexp.MustCompile(`^[a-f0-9]{32}$`)
var filename = regexp.MustCompile(`^[\pL\pN_-][\pL\pN_. -]{0,127}$`)
var conflict = errors.New("file_conflict")

func targetAllowed(r *protocol.Request, target string) bool {
	if path.Clean(target) != target || !filename.MatchString(path.Base(target)) || !r.SafeName(path.Base(target)) {
		return false
	}
	return path.Dir(target) == "/work" || (path.Dir(target) == "/app/output" && outputAllowed(r, target, false))
}

// Directories are pinned by descriptor. Never follow a substituted link on the
// container side, including when publishing a previously absent file.
func directory(parent *os.File, name string, create bool) (*os.File, error) {
	fd := int(parent.Fd())
	if create {
		if err := syscall.Mkdirat(fd, name, 0700); err != nil && err != syscall.EEXIST {
			return nil, security.Denied
		}
	}
	child, err := syscall.Openat(fd, name, syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW|syscall.O_CLOEXEC, 0)
	if err == syscall.ENOENT {
		return nil, os.ErrNotExist
	}
	if err != nil {
		return nil, security.Denied
	}
	return os.NewFile(uintptr(child), name), nil
}

func workDir(id string) (*os.File, error) {
	if !sessionID.MatchString(id) {
		return nil, security.Denied
	}
	tmp, err := os.Open("/tmp")
	if err != nil {
		return nil, security.Denied
	}
	defer tmp.Close()
	work, err := directory(tmp, "jnexus-work-"+id, true)
	if err != nil {
		return nil, err
	}
	var st syscall.Stat_t
	if syscall.Fstat(int(work.Fd()), &st) != nil || st.Uid != 0 || st.Mode&0777 != 0700 {
		work.Close()
		return nil, security.Denied
	}
	if syscall.Flock(int(work.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
		work.Close()
		return nil, errors.New("runtime_busy")
	}
	return work, nil
}

func outputDir(create bool) (*os.File, error) {
	app, err := security.OpenPath("/app", true)
	if err != nil {
		return nil, err
	}
	defer app.Close()
	return directory(app, "output", create)
}

func readAt(dir *os.File, name string) ([]byte, error) {
	fd, _, err := security.Child(int(dir.Fd()), name)
	if err != nil {
		return nil, err
	}
	defer syscall.Close(fd)
	file, err := os.Open("/proc/self/fd/" + strconv.Itoa(fd))
	if err != nil {
		return nil, security.Denied
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		return nil, security.Denied
	}
	return limited(file, maxFile)
}

func limited(file *os.File, limit int64) ([]byte, error) {
	raw, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil {
		return nil, protocol.ReadError
	}
	if int64(len(raw)) > limit {
		return nil, protocol.Oversized
	}
	return raw, nil
}

type targetFile struct {
	dir      *os.File
	name     string
	original []byte
	exists   bool
}

func target(r *protocol.Request, work *os.File, p string) (*targetFile, error) {
	if !targetAllowed(r, p) {
		return nil, security.Denied
	}
	dir := work
	if strings.HasPrefix(p, "/app/output/") {
		var err error
		dir, err = outputDir(false)
		if errors.Is(err, os.ErrNotExist) {
			return &targetFile{name: path.Base(p)}, nil
		}
		if err != nil {
			return nil, err
		}
	}
	t := &targetFile{dir: dir, name: path.Base(p)}
	raw, err := readAt(dir, t.name)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		if dir != work {
			dir.Close()
		}
		return nil, err
	}
	if dir == work && err != nil {
		names, e := work.Readdirnames(maxWorkFiles)
		if e != nil && e != io.EOF {
			return nil, security.Denied
		}
		if _, e = work.Seek(0, 0); e != nil {
			return nil, security.Denied
		}
		if len(names) >= maxWorkFiles {
			return nil, protocol.Oversized
		}
	}
	t.original, t.exists = raw, err == nil
	return t, nil
}

func (t *targetFile) publish(data []byte, remove bool) error {
	if len(data) > maxFile {
		return protocol.Oversized
	}
	if t.dir == nil {
		dir, err := outputDir(true)
		if err != nil {
			return err
		}
		defer dir.Close()
		t.dir = dir
	}
	// Serialize the compare-and-rename across registries writing the same directory.
	if syscall.Flock(int(t.dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
		return conflict
	}
	existing, err := readAt(t.dir, t.name)
	if (err != nil && !errors.Is(err, os.ErrNotExist)) || t.exists != (err == nil) || !bytes.Equal(existing, t.original) {
		return conflict
	}
	fd := int(t.dir.Fd())
	if remove {
		if syscall.Unlinkat(fd, t.name) != nil {
			return protocol.ReadError
		}
		return nil
	}
	tmp, err := os.CreateTemp("/proc/self/fd/"+strconv.Itoa(fd), ".jnexus-*")
	if err != nil {
		return protocol.ReadError
	}
	defer os.Remove(tmp.Name())
	_, err = tmp.Write(data)
	if closeErr := tmp.Close(); err != nil || closeErr != nil {
		return protocol.ReadError
	}
	if syscall.Renameat(fd, path.Base(tmp.Name()), fd, t.name) != nil {
		return protocol.ReadError
	}
	return nil
}
