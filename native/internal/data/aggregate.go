package data

import (
	"encoding/json"
	"math/big"
	"slices"
	"strings"

	"jnexus/internal/protocol"
)

func rowKey(item row, cols []string) (string, error) {
	values := make([]string, len(cols))
	for i, col := range cols {
		v, ok := item[col]
		if !ok {
			return "", unknownColumn
		}
		values[i] = v
	}
	raw, _ := json.Marshal(values)
	return string(raw), nil
}

func metricName(fn, column, alias string) string {
	if alias != "" {
		return alias
	}
	if column == "" {
		return fn
	}
	return fn + "_" + column
}

func aggregate(rows []row, a protocol.Args) ([]row, error) {
	type group struct {
		keys   row
		values []*big.Rat
	}
	groups := []group{}
	index := map[string]int{}
	names := []string{}
	for _, m := range a.Metrics {
		if !slices.Contains([]string{"sum", "count", "min", "max"}, m.Function) || (m.Column == "" && m.Function != "count") {
			return nil, protocol.Invalid
		}
		name := metricName(m.Function, m.Column, m.As)
		if slices.Contains(a.GroupBy, name) || slices.Contains(names, name) {
			return nil, protocol.Invalid
		}
		names = append(names, name)
	}
	if len(a.GroupBy) == 0 {
		groups = append(groups, group{row{}, make([]*big.Rat, len(names))})
		index["[]"] = 0
	}
	for _, item := range rows {
		key, err := rowKey(item, a.GroupBy)
		if err != nil {
			return nil, err
		}
		i, ok := index[key]
		if !ok {
			i = len(groups)
			if (i+1)*(len(names)+len(a.GroupBy)) > maxCells {
				return nil, protocol.Oversized
			}
			index[key] = i
			keys := row{}
			for _, k := range a.GroupBy {
				keys[k] = item[k]
			}
			groups = append(groups, group{keys, make([]*big.Rat, len(names))})
		}
		values := groups[i].values
		for j, m := range a.Metrics {
			raw, ok := item[m.Column]
			if m.Column != "" && !ok {
				return nil, unknownColumn
			}
			if m.Column != "" && raw == "" {
				continue
			}
			v := big.NewRat(1, 1)
			if m.Function != "count" {
				v, err = number(raw)
				if err != nil {
					return nil, err
				}
			}
			prev := values[j]
			switch {
			case prev == nil:
				values[j] = v
			case m.Function == "sum" || m.Function == "count":
				prev.Add(prev, v)
			case m.Function == "max" && v.Cmp(prev) > 0, m.Function == "min" && v.Cmp(prev) < 0:
				values[j] = v
			}
		}
	}
	out := []row{}
	for _, g := range groups {
		for i, n := range names {
			v := g.values[i]
			switch {
			case v != nil:
				g.keys[n] = strings.TrimRight(strings.TrimRight(v.FloatString(9), "0"), ".")
			case a.Metrics[i].Function == "count":
				g.keys[n] = "0"
			default:
				g.keys[n] = ""
			}
		}
		out = append(out, g.keys)
	}
	return out, nil
}
