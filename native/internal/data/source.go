package data

import (
	"bytes"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"path"
	"strings"
	"unicode/utf8"

	"jnexus/internal/document"
	"jnexus/internal/protocol"
	"jnexus/internal/security"
)

type row map[string]string

const maxRows = 20000
const maxCells = 100000

var malformed = errors.New("invalid_table")
var unknownColumn = errors.New("unknown_column")

func load(scope *security.Scope, source, sheet string, header int, delimiter, element string) ([]row, error) {
	if !scope.Allowed(source, false, false) {
		return nil, security.Denied
	}
	f, err := security.OpenPath(source, false)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return nil, protocol.ReadError
	}
	if info.Size() > protocol.DocumentLimit {
		return nil, protocol.Oversized
	}
	if header == 0 {
		header = 1
	}
	if header < 1 || header > 1048576 {
		return nil, protocol.Invalid
	}
	ext := strings.ToLower(path.Ext(source))
	if ext == ".xlsx" {
		matrix, err := document.Table(f, info.Size(), sheet, header)
		if err != nil {
			return nil, err
		}
		return table(matrix)
	}
	raw, err := io.ReadAll(io.LimitReader(f, protocol.DocumentLimit+1))
	if err != nil {
		return nil, protocol.ReadError
	}
	if !utf8.Valid(raw) || bytes.IndexByte(raw, 0) >= 0 {
		return nil, protocol.EncodingError
	}
	raw = bytes.TrimPrefix(raw, []byte("\ufeff"))
	switch ext {
	case ".json":
		return jsonRows(raw)
	case ".xml":
		return xmlRows(raw, element)
	case ".csv":
		if delimiter != "" && (len(delimiter) != 1 || !strings.Contains(",;|\t", delimiter)) {
			return nil, protocol.Invalid
		}
		csv := document.CSVReader(raw, delimiter)
		csv.FieldsPerRecord = -1
		var matrix [][]string
		cells := 0
		for i := 1; ; i++ {
			fields, err := csv.Read()
			if err == io.EOF {
				break
			}
			if err != nil {
				return nil, malformed
			}
			if i < header {
				continue
			}
			if i == header {
				csv.FieldsPerRecord = len(fields)
			}
			cells += len(fields)
			if cells > maxCells || len(matrix) > maxRows {
				return nil, protocol.Oversized
			}
			matrix = append(matrix, fields)
		}
		return table(matrix)
	}
	return nil, protocol.Unsupported
}

// Redact sensitive columns before filters, joins or grouping can inspect them.
func field(name, value string) string {
	if security.Clean(name+":") != name+":" {
		return "[REDACTED]"
	}
	return security.Clean(value)
}

func table(matrix [][]string) ([]row, error) {
	if len(matrix) == 0 || len(matrix[0]) == 0 {
		return nil, malformed
	}
	header := matrix[0]
	if len(header) > 256 || (len(matrix)-1)*len(header) > maxCells {
		return nil, protocol.Oversized
	}
	seen := map[string]bool{}
	for i, k := range header {
		k = strings.TrimSpace(k)
		if k == "" || seen[k] || len(k) > 256 || security.Clean(k) != k {
			return nil, malformed
		}
		header[i] = k
		seen[k] = true
	}
	rows := []row{}
	for _, fields := range matrix[1:] {
		if len(fields) == 0 {
			continue
		}
		item := row{}
		for i, k := range header {
			value := ""
			if i < len(fields) {
				value = fields[i]
			}
			item[k] = field(k, value)
		}
		rows = append(rows, item)
	}
	return rows, nil
}

func jsonRows(raw []byte) ([]row, error) {
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber()
	token, err := decoder.Token()
	if err != nil || token != json.Delim('[') {
		return nil, malformed
	}
	rows := []row{}
	cells := 0
	for decoder.More() {
		var record map[string]any
		if decoder.Decode(&record) != nil || len(record) == 0 {
			return nil, malformed
		}
		cells += len(record)
		if cells > maxCells || len(rows) >= maxRows || len(record) > 256 {
			return nil, protocol.Oversized
		}
		item := row{}
		for k, v := range record {
			if k == "" || len(k) > 256 || security.Clean(k) != k {
				return nil, malformed
			}
			switch v.(type) {
			case nil:
				item[k] = ""
			case string, json.Number, bool:
				item[k] = field(k, fmt.Sprint(v))
			default:
				return nil, malformed
			}
		}
		rows = append(rows, item)
	}
	if _, err := decoder.Token(); err != nil {
		return nil, malformed
	}
	if _, err := decoder.Token(); err != io.EOF {
		return nil, malformed
	}
	return rows, nil
}

// Select repeated elements by local name. Only scalar child fields are accepted.
func xmlRows(raw []byte, element string) ([]row, error) {
	decoder := xml.NewDecoder(bytes.NewReader(raw))
	rows := []row{}
	depth, cells := 0, 0
	var item row
	var key string
	var value strings.Builder
	rowDepth := 0
	roots := 0
	for {
		tok, err := decoder.Token()
		if err == io.EOF {
			break
		}
		if err != nil {
			return nil, malformed
		}
		switch t := tok.(type) {
		case xml.Directive:
			return nil, protocol.Unsupported
		case xml.StartElement:
			depth++
			if depth == 1 {
				roots++
			}
			if item == nil {
				if (element != "" && t.Name.Local == element) || (element == "" && depth == 2) {
					item = row{}
					rowDepth = depth
				}
			} else {
				if depth != rowDepth+1 {
					return nil, malformed
				}
				key = t.Name.Local
				if _, ok := item[key]; ok {
					return nil, malformed
				}
				value.Reset()
			}
		case xml.CharData:
			if item != nil && depth == rowDepth+1 {
				value.Write(t)
			}
		case xml.EndElement:
			if item != nil && depth == rowDepth+1 {
				item[key] = field(key, strings.TrimSpace(value.String()))
				cells++
				if cells > maxCells || len(item) > 256 {
					return nil, protocol.Oversized
				}
			} else if item != nil && depth == rowDepth {
				if len(item) == 0 {
					return nil, malformed
				}
				if len(rows) >= maxRows {
					return nil, protocol.Oversized
				}
				rows = append(rows, item)
				item = nil
			}
			depth--
		}
	}
	if roots != 1 || len(rows) == 0 {
		return nil, malformed
	}
	return rows, nil
}
