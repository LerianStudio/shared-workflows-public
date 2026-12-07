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
