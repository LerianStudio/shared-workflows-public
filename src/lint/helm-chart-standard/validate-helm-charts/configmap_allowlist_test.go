package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// A configmap_key_waivers entry passes for its own chart only; the same key in
// another chart, and a real credential in the waived chart, still fail.
func TestScanConfigMapTemplatesWaiverIsPerChartAndPerKey(t *testing.T) {
	withWaivers(t, config{ConfigMapKeyWaivers: []string{
		"chart-a:SECRETS_BACKEND",
		"chart-b:SECRETS_BACKEND",
	}})

	configMap := "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: probe\ndata:\n" +
		"  SECRETS_BACKEND: {{ .Values.backend | quote }}\n" +
		"  CLIENT_SECRET: {{ .Values.clientSecret | quote }}\n"

	cases := map[string][]string{
		"chart-a": {"CLIENT_SECRET"},
		"chart-b": {"CLIENT_SECRET"},
		"chart-c": {"SECRETS_BACKEND", "CLIENT_SECRET"},
	}
	for chartName, want := range cases {
		chartDir := filepath.Join(t.TempDir(), chartName)
		if err := os.MkdirAll(filepath.Join(chartDir, "templates"), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(chartDir, "templates", "configmap.yaml"), []byte(configMap), 0o600); err != nil {
			t.Fatal(err)
		}

		flagged := map[string]bool{}
		for _, v := range scanConfigMapTemplates(chartDir, chartDir, chartName) {
			flagged[v.Path[strings.LastIndex(v.Path, ":")+1:]] = true
		}
		if len(flagged) != len(want) {
			t.Errorf("%s: flagged %v, want %v", chartName, flagged, want)
		}
		for _, key := range want {
			if !flagged[key] {
				t.Errorf("%s: %s not flagged", chartName, key)
			}
		}
	}
}

// A credential_default_waivers entry matches one chart and one full dotted
// values path; a sibling key and the same path in another chart still fail.
func TestCredentialDefaultWaiverIsPerChartAndPerPath(t *testing.T) {
	withWaivers(t, config{CredentialDefaultWaivers: []string{"chart-a:secrets.LEGACY_PASS"}})

	values := "secrets:\n  LEGACY_PASS: dev-only\n  OTHER_PASS: dev-only\n"
	for chartName, want := range map[string][]string{
		"chart-a": {"secrets.OTHER_PASS"},
		"chart-b": {"secrets.LEGACY_PASS", "secrets.OTHER_PASS"},
	} {
		chartDir := filepath.Join(t.TempDir(), chartName)
		if err := os.MkdirAll(chartDir, 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(chartDir, "values.yaml"), []byte(values), 0o600); err != nil {
			t.Fatal(err)
		}
		flagged := map[string]bool{}
		for _, v := range scanValues(chartDir, chartDir, chartName) {
			if v.Rule == "default-credential" {
				flagged[v.Path[strings.LastIndex(v.Path, ":")+1:]] = true
			}
		}
		if len(flagged) != len(want) {
			t.Errorf("%s: flagged %v, want %v", chartName, flagged, want)
		}
		for _, path := range want {
			if !flagged[path] {
				t.Errorf("%s: %s not flagged", chartName, path)
			}
		}
	}
}
