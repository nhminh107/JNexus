package protocol

import (
	"encoding/json"
	"errors"
	"unicode/utf8"

	"jnexus/internal/security"
)

type Object = map[string]any

type Metric struct {
	Function, Column, As string
}

type Update struct {
	Cell  string
	Value json.RawMessage
}

type Args struct {
	URL, Method           string
	URLs                  []string
	Form                  map[string]string
	JSON                  map[string]any
	VerifyURL             string `json:"verify_url"`
	Confirm               bool
	Action, Text, Key     string
	X, Y, X2, Y2          *int
	DY                    int
	WaitMS                int `json:"wait_ms"`
	Updates               []Update
	Member, SHA256        string
	Columns, Keys, Sheets []string
	Rows                  *int

	Command          string
	Language         string
	Code             string
	Patch            string
	DryRun           bool   `json:"dry_run"`
	TimeoutMS        int    `json:"timeout_ms"`
	WorkingDirectory string `json:"working_directory"`
	OutputPath       string `json:"output_path"`
	Inputs           []string
	Path             string
	Offset           int
	Limit            int
	Query            string
	Start            int `json:"start_line"`
	Count            int `json:"line_count"`
	Page             int
	Mode             string
	Sheet            string
	Range            string
	Crop             []int
	Pattern          string
	Recursive        bool
	Items            []json.RawMessage
	Source           string
	Operation        string
	Select, Distinct []string
	Header           int
	Row              string
	Delimiter        string
	GroupBy          []string `json:"group_by"`
	Normalize        map[string]string
	Filters          []struct {
		Column, Op string
		Value      any
	}
	Metrics []Metric
	Sort    []struct {
		Column string
		Desc   bool
	}
	Join *struct {
		Source, Sheet, Left, Right, Prefix, Mode, Row, Delimiter string
		Header                                                   int
	}
}

type Position struct{ File, Byte, Line, Offset int }

type Request struct {
	Origin, Desktop string
	WebWrite        bool     `json:"web_write"`
	OutputDirs      []string `json:"output_dirs"`
	DeniedOutputs   []string `json:"denied_outputs"`
	RuntimeID       string   `json:"runtime_id"`
	Outputs         []string
	Name            string
	Args            Args
	security.Scope
	Position *Position
	Budget   int `json:"-"`
}

const OutputLimit = 8192
const DocumentLimit = 16 << 20

var (
	Invalid       = errors.New("invalid_arguments")
	Unsupported   = errors.New("unsupported_format")
	Oversized     = errors.New("input_limit")
	EncodingError = errors.New("encoding_error")
	ReadError     = errors.New("read_error")

	BadCursor   = errors.New("invalid_cursor")
	OutputError = errors.New("output_limit")
)

func Size(v any) int { data, _ := json.Marshal(v); return len(data) }

func Boundary(text string, n int) int {
	for n > 0 && n < len(text) && !utf8.RuneStart(text[n]) {
		n--
	}
	return n
}

// A page must fit after JSON escaping, even for quotes and control characters.
func Portion(text string, limit int) string {
	n := Boundary(text, min(len(text), limit))
	for n > 0 && Size(text[:n]) > limit {
		n = Boundary(text, n/2)
	}
	return text[:n]
}

func (r *Request) Space() int {
	if r.Budget > 0 {
		return r.Budget
	}
	return OutputLimit - 256 - Size(r.Args.Path)
}

func Page[T any](r *Request, items []T, limit int) (Object, error) {
	start := r.Position.Offset
	if start > len(items) {
		return nil, BadCursor
	}
	left := r.Space()
	for i := start; i < len(items); i++ {
		left -= Size(items[i]) + 1
		if left < 0 || i-start >= limit {
			if i == start {
				return nil, OutputError
			}
			return Object{"data": items[start:i], "position": Position{Line: 1, Offset: i}}, nil
		}
	}
	return Object{"data": items[start:]}, nil
}
