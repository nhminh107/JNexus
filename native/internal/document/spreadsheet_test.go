package document

import (
	"testing"

	"jnexus/internal/protocol"
)

func TestRangeLimits(t *testing.T) {
	for _, selection := range []string{"A0", "XFE1", "B2:A1", "A1048577", "A1:Z8", "A1:B1:C1"} {
		if _, err := (workbook{}).cells("id", selection); err != protocol.Invalid {
			t.Errorf("expected rejection for %q", selection)
		}
	}
}
