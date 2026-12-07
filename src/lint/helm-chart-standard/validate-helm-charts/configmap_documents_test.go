package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// A Secret that shares a template file with a ConfigMap is not ConfigMap data:
// its credential keys are where they belong, and only the ConfigMap's own keys
// are judged.
func TestScanConfigMapTemplatesReadsOnlyConfigMapDocuments(t *testing.T) {
	withWaivers(t, config{})
	content := "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app\ndata:\n" +
		"  LOG_LEVEL: info\n" +
		"  LEAKED_TOKEN: {{ .Values.token | quote }}\n" +
		"--- # the Secret\n" +
		"apiVersion: v1\nkind: Secret\nmetadata:\n  name: app\ndata:\n" +
		"  DB_PASSWORD: {{ .Values.dbPassword | b64enc }}\n" +
		"  CLIENT_SECRET: {{ .Values.clientSecret | b64enc }}\n"
	chartDir := filepath.Join(t.TempDir(), "chart")
	if err := os.MkdirAll(filepath.Join(chartDir, "templates"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(chartDir, "templates", "config.yaml"), []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	var flagged []string
	for _, v := range scanConfigMapTemplates(chartDir, chartDir, "chart") {
		flagged = append(flagged, v.Path[strings.LastIndex(v.Path, ":")+1:])
	}
	if len(flagged) != 1 || flagged[0] != "LEAKED_TOKEN" {
		t.Errorf("flagged %v, want only the ConfigMap's LEAKED_TOKEN", flagged)
	}
}

// A ConfigMap is a ConfigMap whatever the spelling of its kind line, and a CRLF
// file splits at its separators like an LF one.
func TestScanConfigMapTemplatesKindSpellingsAndLineEnds(t *testing.T) {
	withWaivers(t, config{})
	secret := "apiVersion: v1\nkind: Secret\nmetadata:\n  name: app\ndata:\n  DB_PASSWORD: {{ .Values.db | b64enc }}\n"
	configMap := func(kind string) string {
		return "apiVersion: v1\n" + kind + "\nmetadata:\n  name: app\ndata:\n  API_TOKEN: {{ .Values.token | quote }}\n"
	}
	cases := map[string]string{
		"quoted kind":      configMap(`kind: "ConfigMap"`) + "---\n" + secret,
		"single-quoted":    configMap(`kind: 'ConfigMap'`) + "---\n" + secret,
		"trailing comment": configMap("kind: ConfigMap # app settings") + "---\n" + secret,
		// The Secret leads here, so the ConfigMap is found after a separator
		// too, and a failed CRLF split would flag both keys.
		"CRLF, ConfigMap second": strings.ReplaceAll(secret+"---\n"+configMap("kind: ConfigMap"), "\n", "\r\n"),
		"ConfigMap second":       secret + "---\n" + configMap("kind: ConfigMap"),
	}
	for name, content := range cases {
		chartDir := filepath.Join(t.TempDir(), "chart")
		if err := os.MkdirAll(filepath.Join(chartDir, "templates"), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(chartDir, "templates", "config.yaml"), []byte(content), 0o600); err != nil {
			t.Fatal(err)
		}
		var flagged []string
		for _, v := range scanConfigMapTemplates(chartDir, chartDir, "chart") {
			flagged = append(flagged, v.Path[strings.LastIndex(v.Path, ":")+1:])
		}
		if len(flagged) != 1 || flagged[0] != "API_TOKEN" {
			t.Errorf("%s: flagged %v, want only the ConfigMap's API_TOKEN", name, flagged)
		}
	}
}
