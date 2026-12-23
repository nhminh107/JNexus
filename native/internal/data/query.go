package data

import (
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"

	"jnexus/internal/protocol"
)

func Query(r *protocol.Request) (protocol.Object, error) {
	a := r.Args
	if a.Limit == 0 {
		a.Limit = 100
	}
	if a.Limit < 1 || a.Limit > 200 || (a.Operation != "" && a.Operation != "select" && a.Operation != "aggregate") {
		return nil, protocol.Invalid
	}
	if (a.Operation == "aggregate" || len(a.GroupBy) > 0) && len(a.Metrics) == 0 {
		return nil, protocol.Invalid
	}
	if a.Operation == "select" && len(a.Metrics) > 0 {
		return nil, protocol.Invalid
	}
	rows, err := load(&r.Scope, a.Path, a.Sheet, a.Header, a.Delimiter, a.Row)
	if err != nil {
		return nil, err
	}
	for _, item := range rows {
		for col, mode := range a.Normalize {
			v, ok := item[col]
			if !ok {
				return nil, unknownColumn
			}
			item[col], err = normalizeFrom(v, mode, a.Path)
			if err != nil {
				return nil, err
			}
		}
	}
	if a.Join != nil {
		rows, err = join(r, rows)
		if err != nil {
			return nil, err
		}
	}
	filtered := []row{}
	seen := map[string]bool{}
	for _, item := range rows {
		keep, err := matches(item, a)
		if err != nil {
			return nil, err
		}
		if !keep {
			continue
		}
		if len(a.Distinct) > 0 {
			key, err := rowKey(item, a.Distinct)
			if err != nil {
				return nil, err
			}
			if seen[key] {
				continue
			}
			seen[key] = true
		}
		filtered = append(filtered, item)
	}
	rows = filtered
	if len(a.Metrics) > 0 {
		rows, err = aggregate(rows, a)
		if err != nil {
			return nil, err
		}
	}
	// Apply the last sort key first to preserve the caller's priority.
	for i := len(a.Sort) - 1; i >= 0; i-- {
		order := a.Sort[i]
		numeric := true
		for _, item := range rows {
			v, ok := item[order.Column]
			if !ok {
				return nil, unknownColumn
			}
			if !decimal.MatchString(v) {
				numeric = false
			}
		}
		slices.SortStableFunc(rows, func(x, y row) int {
			l, h := x[order.Column], y[order.Column]
			if order.Desc {
				l, h = h, l
			}
			if numeric {
				a, _ := number(l)
				b, _ := number(h)
				return a.Cmp(b)
			}
			return strings.Compare(l, h)
		})
	}
	result := make([]protocol.Object, 0, len(rows))
	for _, item := range rows {
		out := protocol.Object{}
		if len(a.Select) > 0 {
			for _, key := range a.Select {
				v, ok := item[key]
				if !ok {
					return nil, unknownColumn
				}
				out[key] = v
			}
		} else {
			for key, v := range item {
				out[key] = v
			}
		}
		for _, metric := range a.Metrics {
			key := metricName(metric.Function, metric.Column, metric.As)
			if v, ok := out[key]; ok {
				if v == "" {
					out[key] = nil
				} else {
					out[key] = json.Number(v.(string))
				}
			}
		}
		result = append(result, out)
	}
	page, err := protocol.Page(r, result, a.Limit)
	if err != nil {
		return nil, err
	}
	page["total"] = len(result)
	return page, nil
}

func matches(item row, a protocol.Args) (bool, error) {
	for _, filter := range a.Filters {
		v, ok := item[filter.Column]
		if !ok {
			return false, unknownColumn
		}
		value := fmt.Sprint(filter.Value)
		switch filter.Op {
		case "eq":
			if v != value {
				return false, nil
			}
		case "ne":
			if v == value {
				return false, nil
			}
		case "contains":
			if !strings.Contains(v, value) {
				return false, nil
			}
		case "gt", "gte", "lt", "lte":
			cmp := strings.Compare(v, value)
			if decimal.MatchString(v) && decimal.MatchString(value) {
				x, _ := number(v)
				y, _ := number(value)
				cmp = x.Cmp(y)
			}
			if (filter.Op == "gt" && cmp <= 0) || (filter.Op == "gte" && cmp < 0) || (filter.Op == "lt" && cmp >= 0) || (filter.Op == "lte" && cmp > 0) {
				return false, nil
			}
		default:
			return false, protocol.Invalid
		}
	}
	return true, nil
}

func join(r *protocol.Request, left []row) ([]row, error) {
	j := r.Args.Join
	right, err := load(&r.Scope, j.Source, j.Sheet, j.Header, j.Delimiter, j.Row)
	if err != nil {
		return nil, err
	}
	if j.Prefix == "" {
		j.Prefix = "right."
	}
	if j.Mode != "" && j.Mode != "inner" && j.Mode != "left" {
		return nil, protocol.Invalid
	}
	index := map[string][]row{}
	columns := map[string]bool{}
	for _, item := range right {
		key, ok := item[j.Right]
		if !ok {
			return nil, unknownColumn
		}
		if mode, ok := r.Args.Normalize[j.Left]; ok {
			key, err = normalizeFrom(key, mode, j.Source)
			if err != nil {
				return nil, err
			}
		}
		if key != "" {
			index[key] = append(index[key], item)
		}
		for col := range item {
			columns[col] = true
		}
		if len(columns) > 256 {
			return nil, protocol.Oversized
		}
	}
	out := []row{}
	cells, volume := 0, 0
	for _, item := range left {
		key, ok := item[j.Left]
		if !ok {
			return nil, unknownColumn
		}
		matches := index[key]
		if len(matches) == 0 && j.Mode == "left" {
			matches = []row{nil}
		}
		for _, other := range matches {
			cells += len(item) + len(columns)
			if len(out) >= maxRows || cells > maxCells {
				return nil, protocol.Oversized
			}
			combined := maps.Clone(item)
			for col := range columns {
				name := j.Prefix + col
				if _, exists := item[name]; exists {
					return nil, errors.New("duplicate_column")
				}
				combined[name] = other[col]
			}
			for k, v := range combined {
				volume += len(k) + len(v)
			}
			if volume > 32<<20 {
				return nil, protocol.Oversized
			}
			out = append(out, combined)
		}
	}
	return out, nil
}
