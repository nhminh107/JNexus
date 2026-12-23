package main

import (
	"archive/zip"
	"encoding/xml"
	"errors"
	"io"
	"os"
	"path"
	"regexp"
	"strconv"
	"strings"
)

type workbook map[string]*zip.File

// Stream individual elements so a small range never loads the whole worksheet.
func elements[T any](book workbook, name, tag string, visit func(T) error) error {
	member := book[name]
	if member == nil {
		return unsupported
	}
	stream, err := member.Open()
	if err != nil {
		return documentError
	}
	defer stream.Close()
	decoder := xml.NewDecoder(stream)
	for {
		token, err := decoder.Token()
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return documentError
		}
		if _, directive := token.(xml.Directive); directive {
			return unsupported
		}
		start, ok := token.(xml.StartElement)
		if !ok || start.Name.Local != tag {
			continue
		}
		var item T
		if decoder.DecodeElement(&item, &start) != nil {
			return documentError
		}
		if err = visit(item); err != nil {
			return err
		}
	}
}

type sheetInfo struct {
	Name string `xml:"name,attr"`
	ID   string `xml:"id,attr"`
}
type relationship struct {
	ID     string `xml:"Id,attr"`
	Target string `xml:"Target,attr"`
	Mode   string `xml:"TargetMode,attr"`
}
type richText struct {
	Text string   `xml:"t"`
	Runs []string `xml:"r>t"`
}

func (t richText) value() string { return t.Text + strings.Join(t.Runs, "") }

type cell struct {
	Ref     string   `xml:"r,attr"`
	Type    string   `xml:"t,attr"`
	Value   string   `xml:"v"`
	Inline  richText `xml:"is"`
	Formula *string  `xml:"f"`
}

var coordinate = regexp.MustCompile(`^([A-Z]{1,3})([1-9][0-9]{0,6})$`)

func address(ref string) (int, int) {
	match := coordinate.FindStringSubmatch(ref)
	if match == nil {
		return 0, 0
	}
	col := 0
	for _, c := range match[1] {
		col = col*26 + int(c-'A') + 1
	}
	row, _ := strconv.Atoi(match[2])
	if col > 16384 || row > 1048576 {
		return 0, 0
	}
	return row, col
}

func (book workbook) cells(id, selection string) ([]any, error) {
	first, last, pair := strings.Cut(selection, ":")
	if !pair {
		last = first
	}
	top, left := address(first)
	bottom, right := address(last)
	if top == 0 || left == 0 || bottom < top || right < left || (bottom-top+1)*(right-left+1) > 200 {
		return nil, invalid
	}
	member := ""
	err := elements(book, "xl/_rels/workbook.xml.rels", "Relationship", func(rel relationship) error {
		if rel.ID == id && (rel.Mode == "" || rel.Mode == "Internal") {
			if strings.HasPrefix(rel.Target, "/") {
				member = strings.TrimPrefix(path.Clean(rel.Target), "/")
			} else {
				member = path.Join("xl", rel.Target)
			}
		}
		return nil
	})
	if err != nil {
		return nil, err
	}
	if !strings.HasPrefix(member, "xl/worksheets/") {
		return nil, unsupported
	}
	var selected []cell
	shared := map[int]string{}
	err = elements(book, member, "c", func(c cell) error {
		row, col := address(c.Ref)
		if row < top || row > bottom || col < left || col > right {
			return nil
		}
		if len(selected) >= 200 {
			return oversized
		}
		if c.Type == "s" {
			index, err := strconv.Atoi(c.Value)
			if err != nil || index < 0 {
				return documentError
			}
			shared[index] = ""
		}
		selected = append(selected, c)
		return nil
	})
	if err != nil {
		return nil, err
	}
	count := 0
	if len(shared) > 0 {
		err = elements(book, "xl/sharedStrings.xml", "si", func(t richText) error {
			if _, needed := shared[count]; needed {
				shared[count] = t.value()
			}
			count++
			return nil
		})
		if err != nil {
			return nil, err
		}
	}
	rows := []any{}
	for _, c := range selected {
		switch c.Type {
		case "":
			c.Type = "n"
		case "s":
			i, _ := strconv.Atoi(c.Value)
			if i >= count {
				return nil, documentError
			}
			c.Value = shared[i]
		case "inlineStr":
			c.Value = c.Inline.value()
		}
		item := object{"cell": c.Ref, "type": c.Type}
		key := "value"
		if c.Formula != nil {
			item["formula"] = clean(*c.Formula)
			key = "cached_value"
		}
		if c.Value == "" {
			item[key] = nil
		} else {
			item[key] = clean(c.Value)
		}
		rows = append(rows, item)
	}
	return rows, nil
}

func (r *request) sheet(f *os.File, size int64) (object, error) {
	a := r.Args
	if (a.Sheet == "") != (a.Range == "") {
		return nil, invalid
	}
	archive, err := zip.NewReader(f, size)
	if err != nil {
		return nil, unsupported
	}
	book := workbook{}
	remaining := uint64(32 << 20)
	for _, member := range archive.File {
		if len(archive.File) > 2048 || member.UncompressedSize64 > remaining {
			return nil, errors.New("archive_limit")
		}
		remaining -= member.UncompressedSize64
		book[member.Name] = member
	}
	var id string
	items := []any{}
	err = elements(book, "xl/workbook.xml", "sheet", func(sheet sheetInfo) error {
		if sheet.Name == a.Sheet {
			id = sheet.ID
		}
		items = append(items, clean(sheet.Name))
		return nil
	})
	if err != nil {
		return nil, err
	}
	if a.Sheet != "" {
		if id == "" {
			return nil, errors.New("sheet_not_found")
		}
		items, err = book.cells(id, a.Range)
		if err != nil {
			return nil, err
		}
	}
	start := r.Position.Offset
	if start > len(items) {
		return nil, badCursor
	}
	left := r.space()
	for i := start; i < len(items); i++ {
		left -= encodedSize(items[i]) + 1
		if left < 0 {
			if i == start {
				return nil, outputError
			}
			return object{"data": items[start:i], "position": position{Line: 1, Offset: i}}, nil
		}
	}
	return object{"data": items[start:]}, nil
}
