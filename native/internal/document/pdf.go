package document

import (
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"time"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

func Executable(name string) bool {
	_, err := exec.LookPath("/usr/bin/" + name)
	return err == nil
}

// Poppler gets the opened file on stdin and only fixed flags and a page number.
func poppler(ctx context.Context, f *os.File, name string, args ...string) ([]byte, error) {
	if !Executable(name) {
		return nil, protocol.Unsupported
	}
	if _, err := f.Seek(0, 0); err != nil {
		return nil, protocol.ReadError
	}
	ctx, cancel := context.WithTimeout(ctx, 8*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/bin/"+name, args...)
	cmd.Env = []string{"LC_ALL=C"}
	cmd.Stdin = f
	pipe, err := cmd.StdoutPipe()
	if err != nil || cmd.Start() != nil {
		return nil, documentError
	}
	data, err := io.ReadAll(io.LimitReader(pipe, imageLimit+1))
	if len(data) > imageLimit {
		cancel()
	}
	waitErr := cmd.Wait()
	if len(data) > imageLimit {
		return nil, protocol.Oversized
	}
	if ctx.Err() != nil {
		return nil, errors.New("tool_timeout")
	}
	if err != nil || waitErr != nil {
		return nil, documentError
	}
	return data, nil
}

var pageCount = regexp.MustCompile(`(?m)^Pages:\s+(\d+)`)

func pagesInPDF(ctx context.Context, f *os.File) (int, error) {
	info, err := poppler(ctx, f, "pdfinfo", "-")
	if err != nil {
		return 0, err
	}
	match := pageCount.FindSubmatch(info)
	if match == nil {
		return 0, documentError
	}
	pages, _ := strconv.Atoi(string(match[1]))
	return pages, nil
}
func PDF(r *protocol.Request, ctx context.Context, f *os.File) (protocol.Object, error) {
	pages, err := pagesInPDF(ctx, f)
	if err != nil {
		return nil, err
	}
	page := r.Args.Page
	if page < 1 || page > pages {
		return nil, errors.New("page_out_of_range")
	}
	number := strconv.Itoa(page)
	meta := protocol.Object{"pages": pages, "page": page}
	if r.Args.Mode == "image" {
		data, err := poppler(ctx, f, "pdftoppm", "-f", number, "-l", number, "-scale-to", "1000", "-singlefile", "-png", "-")
		if err != nil {
			return nil, err
		}
		return imageResult(data, meta)
	}
	raw, err := poppler(ctx, f, "pdftotext", "-f", number, "-l", number, "-layout", "-enc", "UTF-8", "-", "-")
	if err != nil {
		return nil, err
	}
	lines := strings.Split(string(raw), "\n")
	for i, line := range lines {
		lines[i] = security.Clean(line)
	}
	text := strings.TrimSpace(strings.Join(lines, "\n"))
	offset := r.Position.Offset
	if offset > len(text) {
		return nil, protocol.BadCursor
	}
	chunk := protocol.Portion(text[offset:], r.Space())
	meta["text"] = chunk
	meta["needs_image"] = text == ""
	out := protocol.Object{"data": meta}
	if offset+len(chunk) < len(text) {
		out["position"] = protocol.Position{Line: 1, Offset: offset + len(chunk)}
	}
	return out, nil
}
