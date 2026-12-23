package document

import (
	"bytes"
	"encoding/csv"
)

// Compare parsed headers so separators inside quoted fields do not count.
func CSVReader(raw []byte, delimiter string) *csv.Reader {
	best := ','
	columns := 0
	if delimiter != "" {
		best = rune(delimiter[0])
	} else {
		for _, sep := range []rune{',', ';', '\t', '|'} {
			reader := csv.NewReader(bytes.NewReader(raw))
			reader.Comma = sep
			if header, err := reader.Read(); err == nil && len(header) > columns {
				columns = len(header)
				best = sep
			}
		}
	}
	reader := csv.NewReader(bytes.NewReader(raw))
	reader.Comma = best
	return reader
}
