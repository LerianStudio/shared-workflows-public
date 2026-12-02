package main

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"strings"

	"gopkg.in/yaml.v3"
)

// config holds every chart-specific exception the validator honours. None of
// them live in code: the repository that owns the charts declares them in its
// own config file, so the reason for each exception sits next to the chart it
// exempts and the validator stays the same for every chart repository.
//
// The file is YAML with four optional top-level lists. Any other top-level key
// is an error, so a misspelled list name fails the run instead of silently
// waiving nothing.
type config struct {
	// CredentialDefaultWaivers exempts a non-empty credential default in
	// values.yaml or values-template.yaml from the default-credential rule.
	// Entry format: "<chart>:<dotted values path>".
	CredentialDefaultWaivers []string `yaml:"credential_default_waivers"`

	// ConfigMapKeyWaivers exempts a ConfigMap template data key whose name reads
	// as a credential but whose value is not one, from the secret-in-configmap
	// rule. Entry format: "<chart>:<ConfigMap data key>".
	ConfigMapKeyWaivers []string `yaml:"configmap_key_waivers"`

	// ExternalSecrets names Secrets a rendered chart may reference without
	// rendering them, because they are provisioned out of band (by the operator
	// before install, or by a subchart's controller at runtime). Entry format:
	// "<Secret name>", as it appears in the render gate's rendered output.
	ExternalSecrets []string `yaml:"external_secrets"`

	// DanglingHostWaivers exempts one host-carrying key of one chart from the
	// collapse-host assertion of the render gate. It is a queue of known defects,
	// not a permanent exemption: fix the chart and delete the entry. Entry
	// format: "<chart>:<ConfigMap data key or container env name>".
	DanglingHostWaivers []string `yaml:"dangling_host_waivers"`
}

// waivers is the loaded config, indexed for lookup. The zero value waives
// nothing, which is what a repository without a config file gets.
type waivers struct {
	credentialDefaults map[string]bool
	configMapKeys      map[string]bool
	externalSecrets    map[string]bool
	danglingHosts      map[string]bool
}

// activeWaivers is read by the rule functions. main loads it once from --config
// before any rule runs; tests set it directly.
var activeWaivers waivers

func newWaivers(c config) waivers {
	return waivers{
		credentialDefaults: toSet(c.CredentialDefaultWaivers),
		configMapKeys:      toSet(c.ConfigMapKeyWaivers),
		externalSecrets:    toSet(c.ExternalSecrets),
		danglingHosts:      toSet(c.DanglingHostWaivers),
	}
}

func toSet(entries []string) map[string]bool {
	set := make(map[string]bool, len(entries))
	for _, entry := range entries {
		set[entry] = true
	}
	return set
}

// loadConfig reads the config file at path. An empty path, or a path that does
// not exist, yields no exceptions and found=false; every other problem (an
// unreadable file, invalid YAML, an unknown top-level key, a malformed or
// duplicated entry) is an error.
func loadConfig(path string) (waivers, bool, error) {
	if path == "" {
		return waivers{}, false, nil
	}
	data, err := os.ReadFile(path)
	if errors.Is(err, fs.ErrNotExist) {
		return waivers{}, false, nil
	}
	if err != nil {
		return waivers{}, false, fmt.Errorf("read config: %w", err)
	}
	c, err := parseConfig(data)
	if err != nil {
		return waivers{}, false, fmt.Errorf("config %s: %w", path, err)
	}
	return newWaivers(c), true, nil
}

func parseConfig(data []byte) (config, error) {
	var c config
	dec := yaml.NewDecoder(bytes.NewReader(data))
	dec.KnownFields(true)
	if err := dec.Decode(&c); err != nil && !errors.Is(err, io.EOF) {
		return config{}, err
	}
	// A second document would be silently ignored by the decode above.
	var extra yaml.Node
	if err := dec.Decode(&extra); !errors.Is(err, io.EOF) {
		return config{}, errors.New("the config must be a single YAML document")
	}

	lists := []struct {
		name      string
		entries   []string
		chartPair bool
	}{
		{"credential_default_waivers", c.CredentialDefaultWaivers, true},
		{"configmap_key_waivers", c.ConfigMapKeyWaivers, true},
		{"external_secrets", c.ExternalSecrets, false},
		{"dangling_host_waivers", c.DanglingHostWaivers, true},
	}
	for _, list := range lists {
		seen := map[string]bool{}
		for _, entry := range list.entries {
			if entry != strings.TrimSpace(entry) || entry == "" {
				return config{}, fmt.Errorf("%s: entry %q must be non-empty and carry no surrounding whitespace", list.name, entry)
			}
			if list.chartPair {
				chart, key, ok := strings.Cut(entry, ":")
				if !ok || chart == "" || key == "" {
					return config{}, fmt.Errorf("%s: entry %q must have the form <chart>:<key>", list.name, entry)
				}
			}
			if seen[entry] {
				return config{}, fmt.Errorf("%s: entry %q is listed twice", list.name, entry)
			}
			seen[entry] = true
		}
	}
	return c, nil
}
