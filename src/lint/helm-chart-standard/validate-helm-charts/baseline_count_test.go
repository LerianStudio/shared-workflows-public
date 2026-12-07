package main

import "testing"

// One baseline entry accepts one violation with its key, not every violation that
// shares it: a README missing a second Chart Contract fragment is a new violation.
func TestBaselineMatchingCounts(t *testing.T) {
	fragment := func(reason string) violation {
		return newViolation("app", "readme-contract", "charts/app/README.md", reason)
	}
	baseline := []violation{fragment("missing source/license")}
	current := []violation{fragment("missing source/license"), fragment("missing values contract")}

	if got := diffViolations(current, baseline); len(got) != 1 {
		t.Fatalf("diffViolations = %d unbaselined, want 1 (the second fragment)", len(got))
	}
	if got := staleViolations(current, baseline); len(got) != 0 {
		t.Fatalf("staleViolations = %d, want 0", len(got))
	}

	// Two recorded, one left: the fixed one is stale, the remaining one is accepted.
	baseline = []violation{fragment("a"), fragment("b")}
	current = []violation{fragment("a")}
	if got := diffViolations(current, baseline); len(got) != 0 {
		t.Fatalf("diffViolations = %d, want 0", len(got))
	}
	if got := staleViolations(current, baseline); len(got) != 1 {
		t.Fatalf("staleViolations = %d, want 1", len(got))
	}

	// A swap: the baseline records fragment A, the README now has A but lacks B.
	// Fixing A leaves its entry stale, and B is a new violation.
	baseline = []violation{fragment("missing fragment A")}
	current = []violation{fragment("missing fragment B")}
	if got := diffViolations(current, baseline); len(got) != 1 {
		t.Fatalf("swap: diffViolations = %d, want 1 (fragment B)", len(got))
	}
	if got := staleViolations(current, baseline); len(got) != 1 {
		t.Fatalf("swap: staleViolations = %d, want 1 (fragment A)", len(got))
	}

	// Two violations identical in chart, rule, path and reason: one baseline
	// entry absorbs one of them, never both, so the second is unbaselined.
	baseline = []violation{fragment("same")}
	current = []violation{fragment("same"), fragment("same")}
	if got := diffViolations(current, baseline); len(got) != 1 {
		t.Fatalf("identical: diffViolations = %d, want 1 (the second copy)", len(got))
	}
	if got := staleViolations(current, baseline); len(got) != 0 {
		t.Fatalf("identical: staleViolations = %d, want 0", len(got))
	}
}
