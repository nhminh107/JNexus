package security

import (
	"errors"
	"fmt"
	"os"
	"path"
	"regexp"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"
)

var Denied = errors.New("permission_denied")
var IsDirectory = errors.New("not_file")

type Scope struct {
	Files, Dirs, Patterns, Excluded []string
	Blocked                         string
	blocked                         *regexp.Regexp
}

func (r *Scope) Prepare() error {
	if r.Blocked == "" {
		return Denied
	}
	re, err := regexp.Compile(r.Blocked)
	if err != nil {
		return Denied
	}
	r.blocked = re
	return nil
}

func matches(pattern, p string) bool {
	if !strings.ContainsAny(pattern, "*?") || path.Dir(pattern) != path.Dir(p) {
		return false
	}
	ok, err := path.Match(path.Base(pattern), path.Base(p))
	return ok && err == nil
}
func under(p, root string) bool { return p == root || strings.HasPrefix(p, root+"/") }

func (r *Scope) Allowed(p string, dir, parent bool) bool {
	if p == "/app" {
		return dir && parent
	}
	if !strings.HasPrefix(p, "/app/") || path.Clean(p) != p || strings.Contains(p, "/.") {
		return false
	}
	root, _, _ := strings.Cut(p[5:], "/")
	switch root {
	case "files", "logs", "config", "chia_se", "backup", "ho_so", "du_lieu_cu":
	default:
		return false
	}
	if len(p) > 1024 || !utf8.ValidString(p) || strings.Contains(p, "\\") || strings.IndexFunc(p, unicode.IsControl) >= 0 || r.blocked == nil || r.blocked.MatchString(p) {
		return false
	}
	for _, x := range r.Excluded {
		if under(p, x) || matches(x, p) {
			return false
		}
	}
	for _, d := range r.Dirs {
		if under(p, d) || (dir && parent && under(d, p)) {
			return true
		}
	}
	for _, pattern := range r.Patterns {
		if (!dir && matches(pattern, p)) || (dir && parent && strings.HasPrefix(pattern, p+"/")) {
			return true
		}
	}
	for _, f := range r.Files {
		if (!dir && f == p) || (dir && parent && strings.HasPrefix(f, p+"/")) {
			return true
		}
	}
	return false
}

// O_PATH lets us check a directory entry without opening a device or FIFO.
func Child(parent int, name string) (int, syscall.Stat_t, error) {
	var stat syscall.Stat_t
	if name == "" || name[0] == '.' {
		return -1, stat, Denied
	}
	const oPath = 0x200000 // Linux O_PATH
	fd, err := syscall.Openat(parent, name, oPath|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0)
	if err == syscall.ENOENT {
		return -1, stat, os.ErrNotExist
	}
	if err != nil {
		return -1, stat, Denied
	}
	err = syscall.Fstat(fd, &stat)
	kind := stat.Mode & syscall.S_IFMT
	if err != nil || !(kind == syscall.S_IFDIR || (kind == syscall.S_IFREG && stat.Nlink == 1)) {
		syscall.Close(fd)
		return -1, stat, Denied
	}
	return fd, stat, nil
}

// Harbor sets cwd to /. Tests set it to a private directory containing app/.
func OpenPath(p string, directory bool) (*os.File, error) {
	if !under(p, "/app") {
		return nil, Denied
	}
	fd, err := syscall.Open(".", syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, Denied
	}
	var info syscall.Stat_t
	for _, part := range strings.Split(p[1:], "/") {
		next, stat, err := Child(fd, part)
		syscall.Close(fd)
		if err != nil {
			return nil, err
		}
		fd, info = next, stat
	}
	defer syscall.Close(fd)
	if !directory && info.Mode&syscall.S_IFMT == syscall.S_IFDIR {
		return nil, IsDirectory
	}
	if directory && info.Mode&syscall.S_IFMT != syscall.S_IFDIR {
		return nil, Denied
	}
	// Reopen the already verified inode, never the user-supplied path.
	f, err := os.Open(fmt.Sprintf("/proc/self/fd/%d", fd))
	if err != nil {
		return nil, Denied
	}
	return f, nil
}

var sensitive = regexp.MustCompile(`(?i)(authorization|cookie|password|secret|api[_-]?key|access[_-]?token|session|token)\s*["']?\s*[:=]|-----BEGIN .*PRIVATE KEY-----|Bearer\s+\S+`)

func Clean(text string) string {
	if sensitive.MatchString(text) {
		return "[REDACTED]"
	}
	return text
}

func (r *Scope) SafeName(name string) bool {
	return name != "" && !path.IsAbs(name) && path.Clean(name) == name &&
		!strings.Contains(name, "\\") && utf8.ValidString(name) && strings.IndexFunc(name, unicode.IsControl) < 0 &&
		!r.blocked.MatchString(name) && Clean(name) == name
}
