package data

import (
	"jnexus/internal/protocol"
	"testing"
)

func TestNormalize(t *testing.T) {
	for _, tc := range []struct{ input, mode, want string }{
		{"1.350.000 đ", "vnd", "1350000"}, {"-", "vnd", "0"}, {"PC- 013", "code", "PC013"},
		{"5/3/2026", "date", "2026-03-05"}, {"05-03-2026", "date", "2026-03-05"},
		{"61", "date", "1900-03-01"}, {"45292", "date", "2024-01-01"},
	} {
		got, err := normalizeFrom(tc.input, tc.mode, "table.xlsx")
		if err != nil || got != tc.want {
			t.Errorf("%s: got %q, %v", tc.input, got, err)
		}
	}
	if _, err := normalizeFrom("45292", "date", "table.csv"); err == nil {
		t.Error("treated CSV number as Excel date")
	}
	if _, err := normalize("60", "excel_date"); err == nil {
		t.Error("accepted fictitious leap day")
	}
	if _, err := normalize("1.5", "vnd"); err == nil {
		t.Error("accepted ambiguous amount")
	}
}

func TestEmptyCount(t *testing.T) {
	args := protocol.Args{}
	args.Metrics = append(args.Metrics, protocol.Metric{Function: "count"})
	rows, err := aggregate(nil, args)
	if err != nil || len(rows) != 1 || rows[0]["count"] != "0" {
		t.Fatalf("count: %v, %v", rows, err)
	}
}

func TestRowKeySeparators(t *testing.T) {
	cols := []string{"a", "b"}
	left, _ := rowKey(row{"a": "1|2", "b": "3"}, cols)
	right, _ := rowKey(row{"a": "1", "b": "2|3"}, cols)
	if left == right {
		t.Fatal("ambiguous group keys")
	}
}
