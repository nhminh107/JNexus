package main

import (
	"bufio"
	"bytes"
	"encoding/csv"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"strconv"
	"strings"
	"unicode/utf8"
)

const (
	maxCols          = 128
	maxHeaderBytes   = 128
	maxCellBytes     = 65536
	maxGroupKeyBytes = 256
	maxGroups        = 10000
)

type group struct {
	key   string
	count int64
	n     int64
	sum   float64
	min   float64
	max   float64
}

type groupOut struct {
	Key   string   `json:"key"`
	Count int64    `json:"count"`
	N     int64    `json:"n"`
	Sum   *float64 `json:"sum"`
	Mean  *float64 `json:"mean"`
	Min   *float64 `json:"min"`
	Max   *float64 `json:"max"`
}

type resultOut struct {
	Rows       int64      `json:"rows"`
	GroupCount int        `json:"group_count"`
	Groups     []groupOut `json:"groups"`
	Truncated  bool       `json:"truncated"`
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err.Error())
		os.Exit(2)
	}
}

func run(args []string) error {
	if len(args) != 4 {
		return errors.New("invalid arguments")
	}

	var comma rune
	switch args[0] {
	case "csv":
		comma = ','
	case "tsv":
		comma = '\t'
	default:
		return errors.New("invalid format")
	}

	groupCol := args[1]
	if groupCol == "" {
		return errors.New("invalid column")
	}
	numCol := args[2]

	limit, err := strconv.Atoi(args[3])
	if err != nil || limit < 1 || limit > 100 {
		return errors.New("invalid limit")
	}

	br := bufio.NewReaderSize(os.Stdin, 64*1024)
	if bom, _ := br.Peek(3); bytes.Equal(bom, []byte{0xEF, 0xBB, 0xBF}) {
		br.Discard(3)
	}
	cr := csv.NewReader(br)
	cr.Comma = comma

	hdr, err := cr.Read()
	if err != nil {
		return errors.New("invalid header")
	}
	if len(hdr) == 0 || len(hdr) > maxCols {
		return errors.New("invalid header")
	}

	colIdx := make(map[string]int, len(hdr))
	for i, raw := range hdr {
		if len(raw) > maxCellBytes {
			return errors.New("cell too large")
		}
		if !utf8.ValidString(raw) {
			return errors.New("invalid utf-8")
		}
		name := trimASCII(raw)
		if len(name) == 0 || len(name) > maxHeaderBytes {
			return errors.New("invalid header")
		}
		if _, exists := colIdx[name]; exists {
			return errors.New("duplicate header")
		}
		colIdx[name] = i
	}

	groupIdx, ok := colIdx[groupCol]
	if !ok {
		return errors.New("missing column")
	}
	numIdx := -1
	if numCol != "" {
		numIdx, ok = colIdx[numCol]
		if !ok {
			return errors.New("missing column")
		}
	}

	cr.ReuseRecord = true

	var rows int64
	groups := make([]*group, 0)
	groupMap := make(map[string]*group)

	for {
		rec, err := cr.Read()
		if errors.Is(err, io.EOF) {
			break
		}
		if err != nil {
			return errors.New("invalid csv")
		}

		for _, cell := range rec {
			if len(cell) > maxCellBytes {
				return errors.New("cell too large")
			}
			if !utf8.ValidString(cell) {
				return errors.New("invalid utf-8")
			}
		}

		rows++

		key := rec[groupIdx]
		if len(key) > maxGroupKeyBytes {
			return errors.New("group key too large")
		}

		g, exists := groupMap[key]
		if !exists {
			if len(groups) >= maxGroups {
				return errors.New("too many groups")
			}
			k := strings.Clone(key)
			g = &group{key: k}
			groupMap[k] = g
			groups = append(groups, g)
		}
		g.count++

		if numIdx >= 0 {
			raw := trimASCII(rec[numIdx])
			if raw != "" {
				v, ok := parseDecimalFloat(raw)
				if !ok {
					return errors.New("invalid number")
				}
				if g.n == 0 {
					g.min = v
					g.max = v
				} else {
					if v < g.min {
						g.min = v
					}
					if v > g.max {
						g.max = v
					}
				}
				g.sum += v
				if math.IsInf(g.sum, 0) || math.IsNaN(g.sum) {
					return errors.New("numeric overflow")
				}
				g.n++
			}
		}
	}

	outCount := len(groups)
	truncated := false
	if outCount > limit {
		outCount = limit
		truncated = true
	}

	outGroups := make([]groupOut, outCount)
	for i := 0; i < outCount; i++ {
		g := groups[i]
		item := groupOut{
			Key:   g.key,
			Count: g.count,
			N:     g.n,
		}
		if g.n > 0 {
			sum := g.sum
			mean := g.sum / float64(g.n)
			minVal := g.min
			maxVal := g.max
			item.Sum = &sum
			item.Mean = &mean
			item.Min = &minVal
			item.Max = &maxVal
		}
		outGroups[i] = item
	}

	out := resultOut{
		Rows:       rows,
		GroupCount: len(groups),
		Groups:     outGroups,
		Truncated:  truncated,
	}

	return json.NewEncoder(os.Stdout).Encode(out)
}

func trimASCII(s string) string {
	return strings.Trim(s, " \t\r\n\v\f")
}

func parseDecimalFloat(s string) (float64, bool) {
	if strings.ContainsAny(s, "xX_") {
		return 0, false
	}
	v, err := strconv.ParseFloat(s, 64)
	return v, err == nil && !math.IsNaN(v) && !math.IsInf(v, 0)
}
