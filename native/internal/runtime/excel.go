package runtime

import (
	"archive/zip"
	"bytes"
	"encoding/json"
	"io"
	"path"
	"slices"
	"strconv"
	"strings"

	"github.com/xuri/excelize/v2"
	"jnexus/internal/protocol"
)

func loadXLSX(raw []byte) (*excelize.File, error) {
	z, err := zip.NewReader(bytes.NewReader(raw), int64(len(raw)))
	if err != nil || len(z.File) > 2048 {
		return nil, protocol.Unsupported
	}
	var size uint64
	seen := map[string]bool{}
	for _, m := range z.File {
		name := strings.ToLower(m.Name)
		if m.UncompressedSize64 > 32<<20-size {
			return nil, protocol.Oversized
		}
		size += m.UncompressedSize64
		if seen[name] || strings.Contains(name, "vbaproject") || strings.HasPrefix(name, "xl/externallinks/") || strings.HasPrefix(name, "xl/embeddings/") {
			return nil, protocol.Unsupported
		}
		seen[name] = true
		f, err := m.Open()
		if err != nil {
			return nil, protocol.ReadError
		}
		_, err = io.Copy(io.Discard, io.LimitReader(f, int64(m.UncompressedSize64)+1))
		f.Close()
		if err != nil {
			return nil, protocol.ReadError
		}
	}
	if !seen["xl/workbook.xml"] {
		return nil, protocol.Unsupported
	}
	book, err := excelize.OpenReader(bytes.NewReader(raw), excelize.Options{UnzipSizeLimit: 32 << 20, UnzipXMLSizeLimit: 32 << 20, RawCellValue: true})
	if err != nil {
		return nil, protocol.Unsupported
	}
	return book, nil
}

func cellValue(u protocol.Update) (any, string, error) {
	x, y, err := excelize.CellNameToCoordinates(u.Cell)
	if err != nil || x > 256 || y > 20000 {
		return nil, "", protocol.Invalid
	}
	ref, _ := excelize.CoordinatesToCellName(x, y)
	if ref != u.Cell {
		return nil, "", protocol.Invalid
	}
	var v any
	if json.Unmarshal(u.Value, &v) != nil {
		return nil, "", protocol.Invalid
	}
	switch x := v.(type) {
	case nil:
		return nil, "", nil
	case bool:
		if x {
			return x, "1", nil
		}
		return x, "0", nil
	case float64:
		return x, strconv.FormatFloat(x, 'f', -1, 64), nil
	case string:
		if len([]rune(x)) <= 32767 {
			return x, x, nil
		}
	}
	return nil, "", protocol.Invalid
}

func editSheet(a protocol.Args, raw []byte) ([]byte, error) {
	if path.Ext(a.OutputPath) != ".xlsx" || a.Sheet == "" || len(a.Updates) == 0 || len(a.Updates) > 2000 {
		return nil, protocol.Invalid
	}
	var book *excelize.File
	if a.Source == "" {
		book = excelize.NewFile()
		if err := book.SetSheetName("Sheet1", a.Sheet); err != nil {
			book.Close()
			return nil, protocol.Invalid
		}
	} else {
		if strings.ToLower(path.Ext(a.Source)) != ".xlsx" {
			return nil, protocol.Unsupported
		}
		var err error
		book, err = loadXLSX(raw)
		if err != nil {
			return nil, err
		}
	}
	defer book.Close()
	a.Sheets = book.GetSheetList()
	if !slices.Contains(a.Sheets, a.Sheet) {
		return nil, protocol.Invalid
	}
	merged, err := book.GetMergeCells(a.Sheet, true)
	if err != nil || len(merged) > 2048 {
		return nil, protocol.Unsupported
	}
	seen := map[string]bool{}
	for _, u := range a.Updates {
		v, _, err := cellValue(u)
		if err != nil || seen[u.Cell] {
			return nil, protocol.Invalid
		}
		// Excelize redirects non-anchor writes to the top-left cell.
		col, row, _ := excelize.CellNameToCoordinates(u.Cell)
		for _, region := range merged {
			x, y, _ := excelize.CellNameToCoordinates(region.GetStartAxis())
			right, bottom, _ := excelize.CellNameToCoordinates(region.GetEndAxis())
			if x <= col && col <= right && y <= row && row <= bottom && (x != col || y != row) {
				return nil, protocol.Invalid
			}
		}
		seen[u.Cell] = true
		// Values are literal. Never translate model text into executable formulas.
		if book.SetCellValue(a.Sheet, u.Cell, v) != nil {
			return nil, protocol.Invalid
		}
	}
	buf, err := book.WriteToBuffer()
	if err != nil {
		return nil, protocol.ReadError
	}
	if err = checkSheet(a, buf.Bytes()); err != nil {
		return nil, err
	}
	return buf.Bytes(), nil
}

func checkSheet(a protocol.Args, b []byte) error {
	book, err := loadXLSX(b)
	if err != nil {
		return err
	}
	defer book.Close()
	names := book.GetSheetList()
	if len(names) == 0 || (len(a.Sheets) > 0 && !slices.Equal(a.Sheets, names)) || (a.Sheet != "" && !slices.Contains(names, a.Sheet)) {
		return mismatch
	}
	for _, u := range a.Updates {
		v, want, err := cellValue(u)
		if err != nil || a.Sheet == "" {
			return protocol.Invalid
		}
		got, err := book.GetCellValue(a.Sheet, u.Cell, excelize.Options{RawCellValue: true})
		if err != nil || want != got {
			return mismatch
		}
		t, err := book.GetCellType(a.Sheet, u.Cell)
		if err != nil {
			return mismatch
		}
		switch v.(type) {
		case bool:
			if t != excelize.CellTypeBool {
				return mismatch
			}
		case string:
			if t != excelize.CellTypeSharedString && t != excelize.CellTypeInlineString {
				return mismatch
			}
		case float64:
			if t != excelize.CellTypeNumber && t != excelize.CellTypeUnset {
				return mismatch
			}
		}
	}
	return nil
}
