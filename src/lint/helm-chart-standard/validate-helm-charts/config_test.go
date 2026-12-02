package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// withWaivers installs the waivers of c for one test and restores the previous
// ones when it ends.
func withWaivers(t *testing.T, c config) {
	t.Helper()
	previous := activeWaivers
	activeWaivers = newWaivers(c)
	t.Cleanup(func() { activeWaivers = previous })
}

func TestParseConfig(t *testing.T) {
	cases := []struct {
		name    string
		body    string
		wantErr string
	}{
		{"empty file", "", ""},
		{"only comments", "# nothing waived\n", ""},
		{"empty lists", "credential_default_waivers: []\nconfigmap_key_waivers: []\nexternal_secrets: []\ndangling_host_waivers: []\n", ""},
		{"every list", "credential_default_waivers: [a:b.c]\nconfigmap_key_waivers: [a:KEY]\nexternal_secrets: [some-secret]\ndangling_host_waivers: [a:HOST]\n", ""},
		{"unknown top-level key", "external_secret: [x]\n", "field external_secret not found"},
		{"list given as a string", "external_secrets: x\n", "cannot unmarshal"},
		{"entry without a chart", "configmap_key_waivers: [KEY]\n", "<chart>:<key>"},
		{"entry with an empty key", "dangling_host_waivers: ['a:']\n", "<chart>:<key>"},
		{"entry with an empty chart", "credential_default_waivers: [':a.b']\n", "<chart>:<key>"},
		{"empty entry", "external_secrets: ['']\n", "non-empty"},
		{"padded entry", "external_secrets: [' x']\n", "surrounding whitespace"},
		{"duplicated entry", "external_secrets: [x, x]\n", "listed twice"},
		{"two documents", "external_secrets: [x]\n---\nexternal_secrets: [y]\n", "single YAML document"},
	}
	for _, c := range cases {
		_, err := parseConfig([]byte(c.body))
		switch {
		case c.wantErr == "" && err != nil:
			t.Errorf("%s: unexpected error %v", c.name, err)
		case c.wantErr != "" && err == nil:
			t.Errorf("%s: no error, want one containing %q", c.name, c.wantErr)
		case c.wantErr != "" && !strings.Contains(err.Error(), c.wantErr):
			t.Errorf("%s: error %q does not contain %q", c.name, err, c.wantErr)
		}
	}
}

// A repository without a config file gets no exceptions, which is a valid state;
// a config file that exists but cannot be used is an error.
func TestLoadConfig(t *testing.T) {
	if w, found, err := loadConfig(""); err != nil || found || len(w.externalSecrets) != 0 {
		t.Errorf("empty path: got found=%v err=%v", found, err)
	}
	if _, found, err := loadConfig(filepath.Join(t.TempDir(), "missing.yml")); err != nil || found {
		t.Errorf("missing file: got found=%v err=%v", found, err)
	}

	bad := filepath.Join(t.TempDir(), "bad.yml")
	if err := os.WriteFile(bad, []byte("unknown: []\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := loadConfig(bad); err == nil || !strings.Contains(err.Error(), bad) {
		t.Errorf("invalid file: error must name the file, got %v", err)
	}

	w, found, err := loadConfig(filepath.Join("testdata", "clean", "config.yml"))
	if err != nil || !found {
		t.Fatalf("fixture config: found=%v err=%v", found, err)
	}
	for name, set := range map[string]map[string]bool{
		"waived-service:secrets.LEGACY_PASS": w.credentialDefaults,
		"waived-service:SECRETS_BACKEND":     w.configMapKeys,
		"operator-made-secret":               w.externalSecrets,
		"collapse-host:DB_HOST":              w.danglingHosts,
	} {
		if !set[name] {
			t.Errorf("fixture config: %s not loaded", name)
		}
	}
}
