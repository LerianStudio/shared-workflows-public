package main

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// A number is a toggle on a token- or key-shaped name (MOCK_TOKEN, API_TOKEN)
// and a credential on a password key: POSTGRES_PASSWORD | default "123456"
// publishes it, and the same literal in values.yaml is already flagged.
func TestNumericTemplateDefaultIsACredentialOnAPasswordKey(t *testing.T) {
	withWaivers(t, config{})
	secret := "apiVersion: v1\nkind: Secret\nmetadata:\n  name: app\nstringData:\n" +
		"  POSTGRES_PASSWORD: {{ .Values.postgresPassword | default \"123456\" | quote }}\n" +
		"  MOCK_TOKEN: {{ .Values.mockToken | default \"0\" | quote }}\n" +
		"  db-pass: {{ .Values.a | default \"1234\" | quote }}\n" +
		"  DB.PASS: {{ .Values.b | default \"1234\" | quote }}\n" +
		"  dbPass: {{ .Values.c | default \"1234\" | quote }}\n" +
		// Words that only end in "pass" are toggles, not passwords.
		"  CACHE_BYPASS: {{ .Values.d | default \"0\" | quote }}\n" +
		"  NAV_COMPASS: {{ .Values.e | default \"90\" | quote }}\n" +
		"  navCompass: {{ .Values.f | default \"90\" | quote }}\n"
	configMap := "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app\ndata:\n" +
		"  RABBITMQ_PASS: {{ .Values.rabbitPass | default \"2024\" | quote }}\n" +
		"  API_TOKEN: {{ .Values.ttl | default \"60\" | quote }}\n"

	chartDir := filepath.Join(t.TempDir(), "chart")
	if err := os.MkdirAll(filepath.Join(chartDir, "templates"), 0o755); err != nil {
		t.Fatal(err)
	}
	for name, content := range map[string]string{"secrets.yaml": secret, "configmap.yaml": configMap} {
		if err := os.WriteFile(filepath.Join(chartDir, "templates", name), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	keys := func(vs []violation) []string {
		var out []string
		for _, v := range vs {
			out = append(out, v.Path[strings.LastIndex(v.Path, ":")+1:])
		}
		return out
	}
	want := []string{"DB.PASS", "POSTGRES_PASSWORD", "RABBITMQ_PASS", "db-pass", "dbPass"}
	got := keys(scanTemplateDefaults(chartDir, chartDir, "chart"))
	slices.Sort(got)
	if !slices.Equal(got, want) {
		t.Errorf("template-default-secret flagged %v, want %v", got, want)
	}
	if got := keys(scanConfigMapTemplates(chartDir, chartDir, "chart")); len(got) != 1 || got[0] != "RABBITMQ_PASS" {
		t.Errorf("secret-in-configmap flagged %v, want only RABBITMQ_PASS", got)
	}
}
