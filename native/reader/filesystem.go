package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path"
	"slices"
	"strings"
	"syscall"
	"unicode"
	"unicode/utf8"
)

func under(p, root string) bool { return p == root || strings.HasPrefix(p, root+"/") }

func (r *request) allowed(p string, dir, parent bool) bool {
	if p == "/app" {
		return dir && parent
	}
	if !strings.HasPrefix(p, "/app/") || len(p) > 1024 || !utf8.ValidString(p) || strings.Contains(p, "\\") || strings.IndexFunc(p, unicode.IsControl) >= 0 || r.blocked.MatchString(p) {
		return false
	}
	for _, x := range r.Excluded {
		if under(p, x) {
			return false
		}
	}
	for _, d := range r.Dirs {
		if under(p, d) || (dir && parent && under(d, p)) {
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
func child(parent int, name string) (int, syscall.Stat_t, error) {
	var stat syscall.Stat_t
	if name == "" || name[0] == '.' {
		return -1, stat, denied
	}
	const oPath = 0x200000 // Linux O_PATH
	fd, err := syscall.Openat(parent, name, oPath|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0)
	if err == syscall.ENOENT {
		return -1, stat, os.ErrNotExist
	}
	if err != nil {
		return -1, stat, denied
	}
	err = syscall.Fstat(fd, &stat)
	kind := stat.Mode & syscall.S_IFMT
	if err != nil || !(kind == syscall.S_IFDIR || (kind == syscall.S_IFREG && stat.Nlink == 1)) {
		syscall.Close(fd)
		return -1, stat, denied
	}
	return fd, stat, nil
}

// Harbor sets cwd to /. Tests set it to a private directory containing app/.
func openPath(p string, directory bool) (*os.File, error) {
	if !under(p, "/app") {
		return nil, denied
	}
	fd, err := syscall.Open(".", syscall.O_RDONLY|syscall.O_DIRECTORY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return nil, denied
	}
	var info syscall.Stat_t
	for _, part := range strings.Split(p[1:], "/") {
		next, stat, err := child(fd, part)
		syscall.Close(fd)
		if err != nil {
			return nil, err
		}
		fd, info = next, stat
	}
	defer syscall.Close(fd)
	if !directory && info.Mode&syscall.S_IFMT == syscall.S_IFDIR {
		return nil, isDirectory
	}
	if directory && info.Mode&syscall.S_IFMT != syscall.S_IFDIR {
		return nil, denied
	}
	// Reopen the already verified inode, never the user-supplied path.
	f, err := os.Open(fmt.Sprintf("/proc/self/fd/%d", fd))
	if err != nil {
		return nil, denied
	}
	return f, nil
}

type entry struct {
	Name string `json:"name"`
	Type string `json:"type"`
	Size *int64 `json:"size"`
}

func (r *request) entries(p string) ([]entry, error) {
	if !r.allowed(p, true, true) {
		return nil, denied
	}
	folder, err := openPath(p, true)
	if err != nil {
		return nil, err
	}
	defer folder.Close()
	names, err := folder.Readdirnames(100001)
	if err != nil && err != io.EOF {
		return nil, readError
	}
	if len(names) > 100000 {
		return nil, errors.New("directory_limit")
	}
	slices.Sort(names)
	items := []entry{}
	for _, name := range names {
		fd, stat, err := child(int(folder.Fd()), name)
		if err != nil {
			continue
		}
		syscall.Close(fd)
		dir := stat.Mode&syscall.S_IFMT == syscall.S_IFDIR
		if !r.allowed(p+"/"+name, dir, true) {
			continue
		}
		if dir {
			items = append(items, entry{name, "directory", nil})
		} else {
			items = append(items, entry{name, "file", &stat.Size})
		}
	}
	return items, nil
}

func (r *request) space() int { return outputLimit - 256 - encodedSize(r.Args.Path) }

func (r *request) list() (object, error) {
	items, err := r.entries(r.Args.Path)
	if err != nil {
		return nil, err
	}
	limit := r.Args.Limit
	if limit == 0 {
		limit = 50
	}
	if limit < 1 || limit > 50 || r.Args.Offset < 0 {
		return nil, invalid
	}
	out := []entry{}
	left := r.space()
	for i := r.Args.Offset; i < len(items); i++ {
		left -= encodedSize(items[i]) + 1
		if left < 0 || len(out) == limit {
			return object{"data": out, "next_offset": i}, nil
		}
		out = append(out, items[i])
	}
	return object{"data": out}, nil
}

var stopWalk = errors.New("stop walk")

func (r *request) walk(p string, depth int, visit func(string) error) error {
	if depth > 32 {
		return errors.New("depth_limit")
	}
	items, err := r.entries(p)
	if err != nil {
		return err
	}
	for _, item := range items {
		name := p + "/" + item.Name
		if item.Type == "directory" {
			err = r.walk(name, depth+1, visit)
		} else {
			err = visit(name)
		}
		if err != nil {
			return err
		}
	}
	return nil
}

func format(p string) string {
	switch strings.ToLower(path.Ext(p)) {
	case ".txt", ".log", ".json", ".csv", ".conf", ".ini", ".service", ".jobs", ".md", ".xml":
		return "read_text"
	case ".pdf":
		return "read_pdf"
	case ".xlsx":
		return "read_sheet"
	case ".png", ".jpg", ".jpeg":
		return "view_image"
	}
	return ""
}

func (r *request) capabilities() (object, error) {
	names := []string{"list_dir", "search_text", "read_text"}
	seen := map[string]bool{}
	err := r.walk("/app", 0, func(p string) error {
		name := format(p)
		if name == "" || name == "read_text" || seen[name] {
			return nil
		}
		seen[name] = true
		if name == "read_pdf" && (!executable("pdfinfo") || !executable("pdftotext")) {
			return nil
		}
		names = append(names, name)
		if len(names) == 6 {
			return stopWalk
		}
		return nil
	})
	if err != nil && err != stopWalk {
		return nil, err
	}
	return object{"data": names}, nil
}
