package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// `| default ""` on a credential key in a ConfigMap is the slot the operator's
// credential fills, in plaintext; a boolean or numeric default is a toggle that
// happens to sit on a credential-shaped name.
func TestScanConfigMapTemplatesFlagsAnEmptyCredentialDefault(t *testing.T) {
	withWaivers(t, config{})
	content := "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app\ndata:\n" +
		"  CLIENT_SECRET: {{ .Values.clientSecret | default \"\" | quote }}\n" +
		"  API_KEY_ENABLED: {{ .Values.apiKeyEnabled | default \"false\" | quote }}\n" +
		"  MOCK_TOKEN: {{ .Values.mockToken | default \"0\" | quote }}\n"
	chartDir := filepath.Join(t.TempDir(), "chart")
	if err := os.MkdirAll(filepath.Join(chartDir, "templates"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(chartDir, "templates", "configmap.yaml"), []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	var flagged []string
	for _, v := range scanConfigMapTemplates(chartDir, chartDir, "chart") {
		flagged = append(flagged, v.Path[strings.LastIndex(v.Path, ":")+1:])
	}
	if len(flagged) != 1 || flagged[0] != "CLIENT_SECRET" {
		t.Errorf("flagged %v, want only CLIENT_SECRET", flagged)
	}
}
