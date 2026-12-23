package workspace

import (
	"path"
	"strings"

	"jnexus/internal/document"
	"jnexus/internal/protocol"
)

func (r *Reader) Capabilities() (protocol.Object, error) {
	names := []string{"list_dir", "search_text", "read_text", "glob", "read_batch", "inspect_file"}
	seen := map[string]bool{}
	err := r.WalkFiles(func(p string) error {
		switch strings.ToLower(path.Ext(p)) {
		case ".csv", ".json", ".xml", ".xlsx":
			if !seen["query_data"] {
				seen["query_data"] = true
				names = append(names, "query_data")
			}
		}
		name := Format(p)
		if name == "" || name == "read_text" || seen[name] {
			return nil
		}
		seen[name] = true
		if name == "read_pdf" && (!document.Executable("pdfinfo") || !document.Executable("pdftotext")) {
			return nil
		}
		names = append(names, name)
		if len(names) == 10 {
			return stopWalk
		}
		return nil
	})
	if err != nil && err != stopWalk {
		return nil, err
	}
	return protocol.Object{"data": names}, nil
}
