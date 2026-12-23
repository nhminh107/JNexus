package data

import (
	"errors"
	"math/big"
	"path"
	"regexp"
	"strconv"
	"strings"
	"time"

	"jnexus/internal/protocol"
)

var badNumber = errors.New("invalid_number")
var decimal = regexp.MustCompile(`^[+-]?[0-9]{1,32}(\.[0-9]{1,9})?$`)
var dong = regexp.MustCompile(`^[+-]?(?:[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+)$`)

func number(s string) (*big.Rat, error) {
	s = strings.TrimSpace(s)
	if !decimal.MatchString(s) {
		return nil, badNumber
	}
	n, ok := new(big.Rat).SetString(s)
	if !ok {
		return nil, badNumber
	}
	return n, nil
}

func normalize(raw, mode string) (string, error) {
	s := strings.TrimSpace(raw)
	switch mode {
	case "trim":
		return s, nil
	case "upper":
		return strings.ToUpper(s), nil
	case "lower":
		return strings.ToLower(s), nil
	case "code":
		return strings.ToUpper(strings.Join(strings.Fields(strings.ReplaceAll(s, "-", "")), "")), nil
	case "vnd":
		s = strings.ToLower(strings.Join(strings.Fields(s), ""))
		for _, suffix := range []string{"vnd", "vnđ", "đ", "₫"} {
			if strings.HasSuffix(s, suffix) {
				s = strings.TrimSuffix(s, suffix)
				break
			}
		}
		if s == "" || s == "-" {
			return "0", nil
		}
		if !dong.MatchString(s) {
			return "", badNumber
		}
		n, err := strconv.ParseInt(strings.ReplaceAll(s, ".", ""), 10, 64)
		if err != nil {
			return "", badNumber
		}
		return strconv.FormatInt(n, 10), nil
	case "date":
		if s == "" {
			return "", nil
		}
		for _, format := range []string{"2/1/2006", "2-1-2006", "2006-01-02"} {
			if d, err := time.Parse(format, s); err == nil {
				return d.Format("2006-01-02"), nil
			}
		}
		return "", errors.New("invalid_date")
	case "excel_date":
		days, err := strconv.Atoi(s)
		if err != nil || days < 1 || days == 60 || days > 2958465 {
			return "", errors.New("invalid_date")
		}
		if days > 60 {
			days--
		}
		return time.Date(1899, 12, 31, 0, 0, 0, 0, time.UTC).AddDate(0, 0, days).Format("2006-01-02"), nil
	}
	return "", protocol.Invalid
}

// Accounting columns often mix Excel serial dates and Vietnamese text dates.
func normalizeFrom(raw, mode, source string) (string, error) {
	if mode == "date" && strings.EqualFold(path.Ext(source), ".xlsx") && decimal.MatchString(raw) {
		mode = "excel_date"
	}
	return normalize(raw, mode)
}
