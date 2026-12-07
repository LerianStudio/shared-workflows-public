package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The standard prescribes a required gate on the path where no bundled
// subchart sources the password (an external database, or the subchart
// disabled). Only a required gate the bundled path also reaches keeps a second
// copy of the subchart's password, and only that one is dual-secret.
func TestScanDualSecretSkipsTheExternalPath(t *testing.T) {
	deps := []chartDependency{{Name: "postgresql"}, {Name: "mongodb", Alias: "auth-db"}}
	req := func(key string) string {
		return "  " + key + ": {{ required \"" + key + " is required\" .Values.x | b64enc }}\n"
	}
	cases := []struct {
		name    string
		secret  string
		flagged bool
	}{
		{"unconditional", req("POSTGRES_PASSWORD"), true},
		{"external database block", "{{- if .Values.global.externalPostgresDefinitions.enabled }}\n" + req("DB_ADMIN_PASSWORD") + "{{- end }}\n", false},
		{"subchart disabled", "{{- if not .Values.postgresql.enabled }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		{"nil-aware disabled", "{{- if eq (toString .Values.postgresql.enabled) \"false\" }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		{"else of subchart enabled", "{{- if .Values.postgresql.enabled }}\n  X: y\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		{"bundled branch", "{{- if .Values.postgresql.enabled }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"else of subchart disabled", "{{- if not .Values.postgresql.enabled }}\n  X: y\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"after the external block closes", "{{- if .Values.externalDatabase }}\n  X: y\n{{- end }}\n" + req("POSTGRES_PASSWORD"), true},
		{"unrelated gate", "{{- if .Values.migrations.enabled }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"aliased subchart disabled", "{{- if not (index .Values \"auth-db\").enabled }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", false},
		{"aliased subchart disabled by index", "{{- if not (index .Values \"auth-db\" \"enabled\") }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", false},
		{"aliased subchart disabled by key", "{{- if not .Values.auth-db.enabled }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", false},
		{"subchart not declared", req("REDIS_PASSWORD"), false},
	}
	for _, c := range cases {
		chartDir := filepath.Join(t.TempDir(), "chart")
		if err := os.MkdirAll(filepath.Join(chartDir, "templates"), 0o755); err != nil {
			t.Fatal(err)
		}
		content := "apiVersion: v1\nkind: Secret\nmetadata:\n  name: app\ndata:\n" + c.secret
		if err := os.WriteFile(filepath.Join(chartDir, "templates", "secrets.yaml"), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		got := scanDualSecret(chartDir, chartDir, "chart", deps)
		if (len(got) > 0) != c.flagged {
			t.Errorf("%s: flagged %v, want flagged=%v", c.name, got, c.flagged)
		}
	}
}

// Block actions are replayed in order: a define frame balances its own end, an
// else-if replaces the condition, and a closed block leaves the stack.
func TestEnclosingConditions(t *testing.T) {
	src := "{{- define \"x\" }}{{ end }}\n{{- if .a }}\n{{- with .b }}{{ end }}\n{{- else if .c }}\n{{/* if .d */}}\n"
	got := enclosingConditions(src)
	if len(got) != 1 || got[0].condition != ".c" || got[0].inElse {
		var parts []string
		for _, c := range got {
			parts = append(parts, c.condition)
		}
		t.Errorf("enclosingConditions = %v (%s), want one open frame on .c", got, strings.Join(parts, ","))
	}
}
