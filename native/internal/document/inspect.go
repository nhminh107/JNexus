package document

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"errors"
	"image"
	"io"
	"os"
	"path"
	"strconv"
	"strings"
	"unicode/utf8"

	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

func Inspect(ctx context.Context, r *protocol.Request, f *os.File, size int64) (protocol.Object, error) {
	ext := strings.ToLower(path.Ext(r.Args.Path))
	meta := protocol.Object{"size": size, "format": strings.TrimPrefix(ext, ".")}
	switch ext {
	case ".pdf":
		pages, err := pagesInPDF(ctx, f)
		if err != nil {
			return nil, err
		}
		start := 1 + r.Position.Offset
		if start < 1 || start > pages {
			return nil, protocol.BadCursor
		}
		end := min(pages, start+min(49, r.Space()/48))
		raw, err := poppler(ctx, f, "pdftotext", "-f", strconv.Itoa(start), "-l", strconv.Itoa(end), "-enc", "UTF-8", "-", "-")
		if err != nil {
			return nil, err
		}
		sections := bytes.SplitN(raw, []byte{'\f'}, end-start+2)
		if len(sections) < end-start+1 {
			return nil, documentError
		}
		types := []protocol.Object{}
		for n := start; n <= end; n++ {
			types = append(types, protocol.Object{"page": n, "has_text": len(bytes.TrimSpace(sections[n-start])) > 0})
		}
		meta["pages"], meta["page_info"] = pages, types
		out := protocol.Object{"data": meta}
		if end < pages {
			out["position"] = protocol.Position{Line: 1, Offset: end}
		}
		return out, nil
	case ".png", ".jpg", ".jpeg":
		cfg, format, err := image.DecodeConfig(f)
		if err != nil {
			return nil, documentError
		}
		meta["format"], meta["width"], meta["height"] = format, cfg.Width, cfg.Height
	case ".xlsx":
		book, err := openBook(f, size)
		if err != nil {
			return nil, err
		}
		sheets := []protocol.Object{}
		err = elements(book, "xl/workbook.xml", "sheet", func(s sheetInfo) error {
			member, err := book.worksheet(s.ID)
			if err != nil {
				return err
			}
			rows, cols, count := 0, 0, 0
			err = elements(book, member, "c", func(c cell) error {
				row, col := address(c.Ref)
				rows = max(rows, row)
				cols = max(cols, col)
				count++
				return nil
			})
			if err != nil {
				return err
			}
			sheets = append(sheets, protocol.Object{"name": security.Clean(s.Name), "rows": rows, "columns": cols, "cells": count})
			return nil
		})
		if err != nil {
			return nil, err
		}
		return metadataPage(r, meta, "sheets", sheets)
	case ".zip", ".tar", ".tgz", ".gz":
		return archiveInfo(r, f, size, meta, ext)
	case ".txt", ".log", ".ini", ".conf", ".service", ".jobs", ".md", ".xml", ".json", ".csv":
		raw, err := io.ReadAll(io.LimitReader(f, protocol.DocumentLimit+1))
		if err != nil {
			return nil, protocol.ReadError
		}
		meta["encoding"] = "unknown"
		switch {
		case bytes.HasPrefix(raw, []byte{0xff, 0xfe}):
			meta["encoding"] = "UTF-16LE"
		case bytes.HasPrefix(raw, []byte{0xfe, 0xff}):
			meta["encoding"] = "UTF-16BE"
		case utf8.Valid(raw) && !bytes.Contains(raw, []byte{0}):
			meta["encoding"] = "UTF-8"
			if bytes.HasPrefix(raw, []byte("\ufeff")) {
				meta["encoding"] = "UTF-8 BOM"
				raw = raw[3:]
			}
			lines := bytes.Count(raw, []byte("\n"))
			if len(raw) > 0 && raw[len(raw)-1] != '\n' {
				lines++
			}
			meta["lines"] = lines
			if ext == ".csv" {
				reader := CSVReader(raw, "")
				header, err := reader.Read()
				if err != nil {
					return nil, documentError
				}
				for i, h := range header {
					header[i] = security.Clean(h)
				}
				meta["delimiter"] = string(reader.Comma)
				meta["header"] = header
			}
		}
	default:
		return nil, protocol.Unsupported
	}
	return protocol.Object{"data": meta}, nil
}

func metadataPage(r *protocol.Request, meta protocol.Object, key string, items []protocol.Object) (protocol.Object, error) {
	page := *r
	page.Budget = r.Space() - protocol.Size(meta) - 64
	if page.Budget <= 0 {
		return nil, protocol.OutputError
	}
	out, err := protocol.Page(&page, items, 100)
	if err != nil {
		return nil, err
	}
	meta[key] = out["data"]
	out["data"] = meta
	return out, nil
}

// Only enumerate regular members. Never unpack an archive to the workspace.
func archiveInfo(r *protocol.Request, f *os.File, size int64, meta protocol.Object, ext string) (protocol.Object, error) {
	limit := errors.New("archive_limit")
	total := uint64(0)
	count := 0
	files := []protocol.Object{}
	add := func(name string, n uint64, regular bool) error {
		count++
		if count > 2048 || n > (32<<20)-total {
			return limit
		}
		total += n
		if regular && r.SafeName(name) {
			files = append(files, protocol.Object{"name": name, "size": n})
		}
		return nil
	}
	if ext == ".zip" {
		z, err := zip.NewReader(f, size)
		if err != nil {
			return nil, documentError
		}
		for _, m := range z.File {
			if err := add(m.Name, m.UncompressedSize64, m.Mode().IsRegular()); err != nil {
				return nil, err
			}
		}
	} else {
		var stream io.Reader = f
		if ext != ".tar" {
			gz, err := gzip.NewReader(f)
			if err != nil {
				return nil, documentError
			}
			defer gz.Close()
			stream = gz
			meta["format"] = "tar.gz"
		}
		bounded := io.LimitedReader{R: stream, N: 36 << 20}
		t := tar.NewReader(&bounded)
		for {
			h, err := t.Next()
			if bounded.N == 0 {
				return nil, limit
			}
			if err == io.EOF {
				break
			}
			if err != nil {
				return nil, documentError
			}
			if err := add(h.Name, uint64(h.Size), h.Typeflag == tar.TypeReg); err != nil {
				return nil, err
			}
		}
	}
	meta["uncompressed_bytes"] = total
	meta["entries"] = len(files)
	return metadataPage(r, meta, "members", files)
}
