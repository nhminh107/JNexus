package workspace

import (
	"errors"
	"io"
	"path"
	"slices"
	"strings"
	"syscall"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

type Reader struct{ *protocol.Request }
type entry struct {
	Name string `json:"name"`
	Type string `json:"type"`
	Size *int64 `json:"size"`
}

func (r *Reader) entries(p string) ([]entry, error) {
	if !r.Allowed(p, true, true) {
		return nil, security.Denied
	}
	folder, err := security.OpenPath(p, true)
	if err != nil {
		return nil, err
	}
	defer folder.Close()
	names, err := folder.Readdirnames(100001)
	if err != nil && err != io.EOF {
		return nil, protocol.ReadError
	}
	if len(names) > 100000 {
		return nil, errors.New("directory_limit")
	}
	slices.Sort(names)
	items := []entry{}
	for _, name := range names {
		fd, stat, err := security.Child(int(folder.Fd()), name)
		if err != nil {
			continue
		}
		syscall.Close(fd)
		dir := stat.Mode&syscall.S_IFMT == syscall.S_IFDIR
		if !r.Allowed(p+"/"+name, dir, true) {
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

func (r *Reader) List() (protocol.Object, error) {
	items, err := r.entries(r.Args.Path)
	if err != nil {
		return nil, err
	}
	limit := r.Args.Limit
	if limit == 0 {
		limit = 50
	}
	if limit < 1 || limit > 50 || r.Args.Offset < 0 {
		return nil, protocol.Invalid
	}
	out := []entry{}
	left := r.Space()
	for i := r.Args.Offset; i < len(items); i++ {
		left -= protocol.Size(items[i]) + 1
		if left < 0 || len(out) == limit {
			return protocol.Object{"data": out, "next_offset": i}, nil
		}
		out = append(out, items[i])
	}
	return protocol.Object{"data": out}, nil
}

var stopWalk = errors.New("stop walk")

// WalkFiles includes only regular files visible under this request's scope.
func (r *Reader) WalkFiles(visit func(string) error) error {
	return r.walk("/app", 32, visit)
}

func (r *Reader) walk(p string, depth int, visit func(string) error) error {
	if depth < 0 {
		return errors.New("depth_limit")
	}
	items, err := r.entries(p)
	if err != nil {
		return err
	}
	for _, item := range items {
		name := p + "/" + item.Name
		if item.Type == "directory" {
			if depth == 0 {
				continue
			}
			err = r.walk(name, depth-1, visit)
		} else {
			err = visit(name)
		}
		if err != nil {
			return err
		}
	}
	return nil
}

func Format(p string) string {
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
