package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"errors"
	"image"
	_ "image/jpeg"
	"image/png"
	"io"
	"os"
	"os/exec"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var documentError = errors.New("document_error")

const imageLimit = 4 << 20

func imageResult(data []byte, meta object) (object, error) {
	if len(data) > imageLimit || !bytes.HasPrefix(data, []byte("\x89PNG\r\n\x1a\n")) {
		return nil, errors.New("image_limit")
	}
	return object{"data": meta, "image": base64.StdEncoding.EncodeToString(data)}, nil
}

func (r *request) image(f *os.File) (object, error) {
	config, _, err := image.DecodeConfig(f)
	if err != nil {
		return nil, unsupported
	}
	w, h := config.Width, config.Height
	if w <= 0 || h <= 0 || w > 32000 || h > 32000 || w*h > 16000000 {
		return nil, errors.New("image_limit")
	}
	crop := r.Args.Crop
	if crop == nil {
		crop = []int{0, 0, w, h}
	}
	if len(crop) != 4 {
		return nil, invalid
	}
	x, y, width, height := crop[0], crop[1], crop[2], crop[3]
	if x < 0 || y < 0 || width < 1 || height < 1 || x > w-width || y > h-height {
		return nil, invalid
	}
	if _, err = f.Seek(0, 0); err != nil {
		return nil, readError
	}
	src, _, err := image.Decode(f)
	if err != nil {
		return nil, documentError
	}
	scale := max(width, height, 1000)
	dx, dy := max(1, width*1000/scale), max(1, height*1000/scale)
	dst := image.NewNRGBA(image.Rect(0, 0, dx, dy))
	for j := 0; j < dy; j++ {
		for i := 0; i < dx; i++ {
			dst.Set(i, j, src.At(x+i*width/dx, y+j*height/dy))
		}
	}
	var buf bytes.Buffer
	encoder := png.Encoder{CompressionLevel: png.BestSpeed}
	if encoder.Encode(&buf, dst) != nil {
		return nil, documentError
	}
	return imageResult(buf.Bytes(), object{"width": w, "height": h, "crop": crop})
}

func executable(name string) bool {
	_, err := exec.LookPath("/usr/bin/" + name)
	return err == nil
}

// Poppler gets the opened file on stdin and only fixed flags and a page number.
func poppler(ctx context.Context, f *os.File, name string, args ...string) ([]byte, error) {
	if !executable(name) {
		return nil, unsupported
	}
	if _, err := f.Seek(0, 0); err != nil {
		return nil, readError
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
		return nil, oversized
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

func (r *request) pdf(ctx context.Context, f *os.File) (object, error) {
	info, err := poppler(ctx, f, "pdfinfo", "-")
	if err != nil {
		return nil, err
	}
	match := pageCount.FindSubmatch(info)
	if match == nil {
		return nil, documentError
	}
	pages, _ := strconv.Atoi(string(match[1]))
	page := r.Args.Page
	if page < 1 || page > pages {
		return nil, errors.New("page_out_of_range")
	}
	number := strconv.Itoa(page)
	meta := object{"pages": pages, "page": page}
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
		lines[i] = clean(line)
	}
	text := strings.TrimSpace(strings.Join(lines, "\n"))
	offset := r.Position.Offset
	if offset > len(text) {
		return nil, badCursor
	}
	chunk := portion(text[offset:], r.space())
	meta["text"] = chunk
	meta["needs_image"] = text == ""
	out := object{"data": meta}
	if offset+len(chunk) < len(text) {
		out["position"] = position{Line: 1, Offset: offset + len(chunk)}
	}
	return out, nil
}
