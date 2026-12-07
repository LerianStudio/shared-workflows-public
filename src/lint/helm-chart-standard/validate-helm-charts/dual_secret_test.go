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
		// Helm keeps an aliased subchart's values under its alias only, so a
		// condition on the plain chart name says nothing about it.
		{"aliased subchart, plain name disabled", "{{- if not .Values.mongodb.enabled }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", true},
		{"aliased subchart, else of plain name", "{{- if .Values.mongodb.enabled }}\n  X: y\n{{- else }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", true},
		{"subchart not declared", req("REDIS_PASSWORD"), false},
		// Gates the bundled path reaches stay flagged, whatever words their
		// condition happens to contain.
		{"nil-aware enabled", "{{- if ne (toString .Values.postgresql.enabled) \"false\" }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"else of nil-aware enabled", "{{- if ne (toString .Values.postgresql.enabled) \"false\" }}\n  X: y\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		{"enabled and an unrelated negation", "{{- if and .Values.postgresql.enabled (not .Values.secrets.existingSecret) }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"else of a compound enabled", "{{- if and .Values.postgresql.enabled .Values.app.createSecret }}\n  X: y\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"another datastore external", "{{- if .Values.mongodb.external }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"external negated", "{{- if not .Values.postgresql.external }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"own external selector", "{{- if .Values.postgresql.external }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		// Settings of the bundled subchart that merely mention external do not
		// replace the bundled database.
		// The bare external map and fields under it are truthy while the
		// bundled database runs; only the map's enabled flag counts.
		{"bare external map", "{{- if .Values.global.externalPostgresDefinitions }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"field under the external map", "{{- if .Values.global.externalPostgresDefinitions.connection.host }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"aliased own external, index form", "{{- if (index .Values \"auth-db\").external }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", false},
		{"aliased own external, index args", "{{- if index .Values \"auth-db\" \"external\" }}\n" + req("MONGO_PASSWORD") + "{{- end }}\n", false},
		// A compact else-if arm is parsed for its own predicate.
		{"compact else-if on enabled, then else", "{{- if .Values.app.x }}\n  X: y\n{{- else if(.Values.postgresql.enabled) }}\n  Z: w\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		{"bundled subchart's externalAccess", "{{- if .Values.postgresql.externalAccess.enabled }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		{"bundled subchart's allowExternal", "{{- if .Values.postgresql.primary.networkPolicy.allowExternal }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
		// An else-if arm runs only after the enabled test failed.
		{"else if after enabled", "{{- if .Values.postgresql.enabled }}\n  X: y\n{{- else if .Values.app.createSecret }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", false},
		// An inner block written across lines or with a tab still opens a
		// frame, so its else cannot turn the outer bundled branch into an else.
		// The password sits in the inner else: a missed inner opener would
		// make that else act on the outer bundled block and exempt it.
		{"multiline inner if", "{{- if .Values.postgresql.enabled }}\n{{- if\n  .Values.app.flag }}\n  X: y\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n{{- end }}\n", true},
		{"tabbed inner if", "{{- if .Values.postgresql.enabled }}\n{{- if\t.Values.app.flag }}\n  X: y\n{{- else }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n{{- end }}\n", true},
		{"inner if with no space before its parenthesis", "{{- if .Values.postgresql.enabled }}\n{{- if(.Values.app.flag) }}\n  X: y\n{{- else if(.Values.app.other) }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n{{- end }}\n", true},
		{"unbalanced blocks", "{{- end }}\n{{- if not .Values.postgresql.enabled }}\n" + req("POSTGRES_PASSWORD") + "{{- end }}\n", true},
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
// else-if keeps the failed earlier condition, and a closed block leaves the
// stack.
func TestEnclosingConditions(t *testing.T) {
	src := "{{- define \"x\" }}{{ end }}\n{{- if .a }}\n{{- with .b }}{{ end }}\n{{- else if .c }}\n{{/* if .d */}}\n"
	got, ok := enclosingConditions(src)
	if !ok || len(got) != 1 || got[0].condition != ".c" || strings.Join(got[0].failed, ",") != ".a" {
		t.Errorf("enclosingConditions = %+v (ok=%v), want one open frame on .c after .a failed", got, ok)
	}
	if _, ok := enclosingConditions("{{- end }}"); ok {
		t.Error("an end with nothing open must report the structure as unknown")
	}
}
