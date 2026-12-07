package main

import (
	"bytes"
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

const chartTypeAnnotation = "lerian.studio/chart-type"

var allowedChartTypes = map[string]bool{
	"single-service":     true,
	"multi-component":    true,
	"dependency-wrapper": true,
	"library":            true,
}

var credentialURLPattern = regexp.MustCompile(`^[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/@]+:[^\s/@]+@`)

// templateDefaultPattern captures Helm pipelines of the form
//
//	KEY: {{ .Values.<...>.SOME_KEY | default "literal" ... }}
//
// so the validator can flag non-empty secret defaults that live in templates
// (not values.yaml). Group 1 is the YAML/template key, group 2 is the quoted
// default literal.
//
// Limitation: the `[^}]*` segments cannot span a literal `}` (e.g. a default
// containing a brace, or a pipeline that crosses the closing `}}` onto another
// line). Such forms are not matched and would slip past this check; they are
// rare in practice, so the simple single-line pattern is kept deliberately.
var templateDefaultPattern = regexp.MustCompile(`(?m)^\s*([A-Za-z0-9_.-]+)\s*:\s*\{\{[^}]*\|\s*default\s+"([^"]*)"[^}]*\}\}`)

// dualSecretRequiredPattern matches a Secret data line whose value is gated by a
// Helm `required` on an infra-internal password key, e.g.
//
//	POSTGRES_PASSWORD: {{ required "app.secrets.POSTGRES_PASSWORD is required" ... }}
//
// Such a `required` gate co-existing with the matching bundled Bitnami subchart is
// the dual-secret smell: the app keeps its own copy of a password the subchart
// already owns. After single-sourcing, the infra key is read via secretKeyRef and
// only conditionally written (no `required`), so it no longer matches.
var dualSecretRequiredPattern = regexp.MustCompile(`(?m)^\s*([A-Za-z0-9_]+)\s*:\s*\{\{[^}]*\brequired\b[^}]*\}\}`)

type chartYAML struct {
	Type         string            `yaml:"type"`
	Annotations  map[string]string `yaml:"annotations"`
	Dependencies []chartDependency `yaml:"dependencies"`
}

type chartDependency struct {
	Name       string `yaml:"name"`
	Alias      string `yaml:"alias"`
	Repository string `yaml:"repository"`
}

type violation struct {
	Chart  string `yaml:"chart"`
	Rule   string `yaml:"rule"`
	Path   string `yaml:"path"`
	Reason string `yaml:"reason"`
}

type baselineFile struct {
	Violations []violation `yaml:"violations"`
}

type renderRow struct {
	Chart  string
	Status string
	Class  string
	Detail string
}

func main() {
	root := flag.String("root", "../..", "repository root")
	baselinePath := flag.String("baseline", "", "baseline YAML path")
	writeBaseline := flag.Bool("write-baseline", false, "write current static violations to the baseline path")
	strict := flag.Bool("strict", false, "fail on any static violation or baseline entry")
	allowStaleBaseline := flag.Bool("allow-stale-baseline", false, "allow stale baseline entries in baseline mode")
	renderGate := flag.Bool("render-gate", false, "run blocking helm dependency build and template validation")
	allCharts := flag.Bool("all", false, "select all charts for render gate")
	selectedCharts := flag.String("charts", "", "comma-separated chart names for render gate")
	sampleValuesDir := flag.String("sample-values-dir", "", "directory containing per-chart sample values for render gate")
	configPath := flag.String("config", "", "chart exceptions config YAML path (missing file = no exceptions)")
	flag.Parse()

	repoRoot, err := filepath.Abs(*root)
	if err != nil {
		fatal(err)
	}

	loaded, found, err := loadConfig(*configPath)
	if err != nil {
		fatal(err)
	}
	if *configPath != "" && !found {
		fmt.Fprintf(os.Stderr, "no config at %s: no chart exceptions applied\n", *configPath)
	}
	activeWaivers = loaded

	if *renderGate {
		chartSelection, err := parseRenderGateSelection(*allCharts, *selectedCharts)
		if err != nil {
			fatal(err)
		}
		valuesDir := *sampleValuesDir
		if valuesDir != "" {
			if valuesDir, err = filepath.Abs(valuesDir); err != nil {
				fatal(err)
			}
		}

		rows, err := buildRenderGate(repoRoot, chartSelection, valuesDir)
		if err != nil {
			fatal(err)
		}
		printRenderRows(rows)
		if renderRowsFailed(rows) {
			os.Exit(1)
		}
		return
	}

	violations, err := collectViolations(repoRoot)
	if err != nil {
		fatal(err)
	}

	if *writeBaseline {
		if *baselinePath == "" {
			fatal(errors.New("--baseline is required with --write-baseline"))
		}
		if err := writeBaselineFile(*baselinePath, violations); err != nil {
			fatal(err)
		}
		fmt.Printf("baseline written to %s (%d violations)\n", *baselinePath, len(violations))
		return
	}

	if *strict {
		// Strict mode fails on any current violation. When a baseline is named it
		// must also be empty, so drift cannot be hidden by adding to it in the
		// same change; without one there is nothing else to check.
		var baseline []violation
		if *baselinePath != "" {
			baseline, err = readBaselineViolations(*baselinePath)
			if err != nil {
				printViolations("current violations", violations)
				fatal(err)
			}
		}

		printStrictSummary(violations, baseline)
		if len(violations) > 0 {
			printViolations("current violations", violations)
		}
		if len(baseline) > 0 {
			printViolations("baseline entries", baseline)
		}
		if len(violations) > 0 || len(baseline) > 0 {
			os.Exit(1)
		}
		return
	}

	if *baselinePath == "" {
		printViolations("unbaselined violations", violations)
		fatal(errors.New("--baseline is required for validation"))
	}

	baselineViolations, err := readBaselineViolations(*baselinePath)
	if err != nil {
		printViolations("current violations", violations)
		fatal(err)
	}

	unbaselined := diffViolations(violations, baselineViolations)
	stale := staleViolations(violations, baselineViolations)
	printSummary(violations, unbaselined, stale)
	printRuleSummary("current violations by rule", violations)
	printRuleSummary("unbaselined violations by rule", unbaselined)
	printRuleSummary("stale baseline entries by rule", stale)
	if len(unbaselined) > 0 {
		printViolations("unbaselined violations", unbaselined)
		os.Exit(1)
	}
	if len(stale) > 0 && !*allowStaleBaseline {
		printViolations("stale baseline entries", stale)
		os.Exit(1)
	}
}

func collectViolations(root string) ([]violation, error) {
	chartDirs, err := chartDirectories(root)
	if err != nil {
		return nil, err
	}

	var violations []violation
	for _, chartDir := range chartDirs {
		chartName := filepath.Base(chartDir)
		chartPath := filepath.Join(chartDir, "Chart.yaml")
		chartRel := rel(root, chartPath)

		chartData, err := os.ReadFile(chartPath)
		if err != nil {
			violations = append(violations, newViolation(chartName, "missing-chart-yaml", chartRel, "Chart.yaml is required for every chart directory"))
			continue
		}

		var chart chartYAML
		if err := yaml.Unmarshal(chartData, &chart); err != nil {
			violations = append(violations, newViolation(chartName, "invalid-chart-yaml", chartRel, err.Error()))
			continue
		}

		chartType := chart.Annotations[chartTypeAnnotation]
		if !allowedChartTypes[chartType] {
			violations = append(violations, newViolation(chartName, "invalid-chart-type", chartRel, "Chart.yaml must set annotations.lerian.studio/chart-type to single-service, multi-component, dependency-wrapper, or library"))
		}

		isLibrary := chart.Type == "library"
		if chart.Type != "application" && !isLibrary {
			violations = append(violations, newViolation(chartName, "invalid-chart-kind", chartRel, "Chart.yaml type must be application or library"))
		}

		// The library annotation and the Helm chart kind must agree, so an
		// application chart cannot claim chart-type: library to skip requirements.
		if (chartType == "library") != isLibrary {
			violations = append(violations, newViolation(chartName, "chart-type-mismatch", chartRel, "annotations.lerian.studio/chart-type: library requires (and only applies to) Chart.yaml type: library"))
		}

		for _, required := range []string{"README.md", "values.yaml"} {
			path := filepath.Join(chartDir, required)
			if !fileExists(path) {
				violations = append(violations, newViolation(chartName, "missing-"+strings.TrimSuffix(strings.ToLower(required), ".md"), rel(root, path), required+" is required"))
			}
		}
		violations = append(violations, validateReadmeContract(root, chartDir, chartName, chartType)...)

		if chartType != "dependency-wrapper" && !isLibrary {
			valuesTemplate := filepath.Join(chartDir, "values-template.yaml")
			if !fileExists(valuesTemplate) {
				violations = append(violations, newViolation(chartName, "missing-values-template", rel(root, valuesTemplate), "application charts must provide values-template.yaml"))
			}

			helper := filepath.Join(chartDir, "templates", "_helpers.tpl")
			if !fileExists(helper) {
				violations = append(violations, newViolation(chartName, "missing-helpers", rel(root, helper), "application charts must use templates/_helpers.tpl"))
			}
		}

		if len(chart.Dependencies) > 0 {
			lock := filepath.Join(chartDir, "Chart.lock")
			if !fileExists(lock) {
				violations = append(violations, newViolation(chartName, "dependency-lock", rel(root, lock), "charts with dependencies must commit Chart.lock or document a permanent exception"))
			}
		}

		violations = append(violations, findForbiddenTemplateNames(root, chartDir, chartName)...)
		violations = append(violations, scanValues(root, chartDir, chartName)...)
		violations = append(violations, scanTemplateDefaults(root, chartDir, chartName)...)
		violations = append(violations, scanConfigMapTemplates(root, chartDir, chartName)...)
		violations = append(violations, scanValuesTemplate(root, chartDir, chartName)...)
		violations = append(violations, scanDualSecret(root, chartDir, chartName, chart.Dependencies)...)
	}

	sortViolations(violations)
	return violations, nil
}

func chartDirectories(root string) ([]string, error) {
	chartsRoot := filepath.Join(root, "charts")
	entries, err := os.ReadDir(chartsRoot)
	if err != nil {
		return nil, err
	}

	var dirs []string
	for _, entry := range entries {
		if entry.IsDir() {
			dirs = append(dirs, filepath.Join(chartsRoot, entry.Name()))
		}
	}
	sort.Strings(dirs)
	return dirs, nil
}

func findForbiddenTemplateNames(root, chartDir, chartName string) []violation {
	var violations []violation
	templatesDir := filepath.Join(chartDir, "templates")
	if !dirExists(templatesDir) {
		return violations
	}

	_ = filepath.WalkDir(templatesDir, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil
		}

		switch d.Name() {
		case "helpers.tpl":
			violations = append(violations, newViolation(chartName, "nonstandard-helper-name", rel(root, path), "use _helpers.tpl, not helpers.tpl"))
		case "secret.yaml", "secrets.yml":
			violations = append(violations, newViolation(chartName, "nonstandard-secret-template-name", rel(root, path), "use secrets.yaml for Secret templates"))
		}
		return nil
	})

	return violations
}

func validateReadmeContract(root, chartDir, chartName, chartType string) []violation {
	readmePath := filepath.Join(chartDir, "README.md")
	data, err := os.ReadFile(readmePath)
	if err != nil {
		return nil
	}

	content := strings.ToLower(string(data))
	requiredFragments := []string{
		"## chart contract",
		"chart type: `" + chartType + "`",
		"required secrets:",
		"dependency notes:",
		"production overrides:",
		"source/license:",
	}

	var violations []violation
	for _, fragment := range requiredFragments {
		if !strings.Contains(content, fragment) {
			violations = append(violations, newViolation(chartName, "readme-contract", rel(root, readmePath), "README.md must include Chart Contract fragment: "+fragment))
		}
	}
	return violations
}

func scanValues(root, chartDir, chartName string) []violation {
	valuesPath := filepath.Join(chartDir, "values.yaml")
	data, err := os.ReadFile(valuesPath)
	if err != nil {
		return nil
	}

	var doc yaml.Node
	if err := yaml.Unmarshal(data, &doc); err != nil {
		return []violation{newViolation(chartName, "invalid-values-yaml", rel(root, valuesPath), err.Error())}
	}

	var violations []violation
	if len(doc.Content) > 0 {
		walkValues(root, chartName, valuesPath, doc.Content[0], nil, false, &violations)
	}
	return violations
}

// scanTemplateDefaults walks templates/**/*.yaml looking for secret-like keys
// that fall back to a non-empty literal via `| default "..."`. Empty defaults
// (`| default ""`) and `required` gates are intentionally allowed; a non-empty
// default renders a published credential whenever the operator does not
// override it. This closes the gap where values.yaml is clean but the template
// re-introduces the secret (e.g. a `| default "lerian"` on a password key).
func scanTemplateDefaults(root, chartDir, chartName string) []violation {
	templatesDir := filepath.Join(chartDir, "templates")
	if !dirExists(templatesDir) {
		return nil
	}

	var violations []violation
	_ = filepath.WalkDir(templatesDir, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil
		}
		ext := strings.ToLower(filepath.Ext(d.Name()))
		if ext != ".yaml" && ext != ".yml" && ext != ".tpl" {
			return nil
		}

		data, readErr := os.ReadFile(path)
		if readErr != nil {
			return nil
		}

		for _, match := range templateDefaultPattern.FindAllStringSubmatch(string(data), -1) {
			key := match[1]
			def := strings.TrimSpace(match[2])
			if !isTemplateSecretKey(key) {
				continue
			}
			if !isCredentialLikeDefault(def) && !isNumericPasswordDefault(key, def) {
				continue
			}
			violations = append(violations, newViolation(chartName, "template-default-secret", rel(root, path)+":"+key, fmt.Sprintf("%s falls back to a non-empty default %q; use required or default to empty", key, def)))
		}
		return nil
	})

	return violations
}

// configMapKindPattern matches a `kind: ConfigMap` line in a template file,
// quoted or not, with or without a trailing comment or a CRLF line end.
var configMapKindPattern = regexp.MustCompile(`(?m)^\s*kind:\s*["']?ConfigMap["']?\s*(#.*)?\r?$`)

// configMapDataKeyPattern captures a data-block key/value in a ConfigMap
// template, e.g.
//
//	SOME_PASSWORD: {{ .Values.x }}
//
// Group 1 is the key name, group 2 the (template) value text. Pure-template
// lines ({{- if ... }}, comments) do not match because they lack the `KEY:`
// shape.
var configMapDataKeyPattern = regexp.MustCompile(`^\s+([A-Za-z0-9_.-]+)\s*:\s*(\S.*)$`)

// configMapDefaultLiteralPattern extracts the `| default "X"` literal from a
// ConfigMap value, mirroring templateDefaultPattern. Used to skip config flags
// (booleans/numbers) authored on a secret-shaped key, e.g.
// API_KEY_ENABLED: {{ ... | default "false" }}.
var configMapDefaultLiteralPattern = regexp.MustCompile(`\|\s*default\s+"([^"]*)"`)

// scanConfigMapTemplates scans rendered-kind ConfigMap templates (templates/**.yaml
// with `kind: ConfigMap`) for data keys whose names classify as secret-like.
// Unlike scanValues, which only walks values.yaml, this catches a credential key
// authored directly into a ConfigMap template payload — a Secret value that
// would be persisted in plaintext as ConfigMap data. Template control lines and
// non-data sections (metadata, labels) are skipped by tracking the `data:` block.
func scanConfigMapTemplates(root, chartDir, chartName string) []violation {
	templatesDir := filepath.Join(chartDir, "templates")
	if !dirExists(templatesDir) {
		return nil
	}

	var violations []violation
	_ = filepath.WalkDir(templatesDir, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil
		}
		ext := strings.ToLower(filepath.Ext(d.Name()))
		if ext != ".yaml" && ext != ".yml" {
			return nil
		}

		data, readErr := os.ReadFile(path)
		if readErr != nil {
			return nil
		}
		// A file can hold a ConfigMap and a Secret side by side; only the
		// ConfigMap documents carry plaintext data, so a credential key in the
		// Secret next to it is not secret-in-configmap.
		configMapData := map[string]string{}
		for _, document := range templateDocuments(string(data)) {
			if !configMapKindPattern.MatchString(document) {
				continue
			}
			for key, value := range configMapDataKeys(document) {
				configMapData[key] = value
			}
		}

		for key, value := range configMapData {
			if !isTemplateSecretKey(key) || activeWaivers.configMapKeys[chartName+":"+key] {
				continue
			}
			// Skip config flags authored on a secret-shaped key: a value whose
			// `| default "X"` literal is a boolean/number (e.g.
			// API_KEY_ENABLED | default "false", MOCK_TOKEN | default "false")
			// is a toggle, not a credential. An empty default is not a toggle:
			// `| default ""` only means the operator's credential lands here in
			// plaintext, and neither is a number on a password key. Keys without
			// such a default (a reference or hardcoded literal) are flagged.
			if def := configMapDefaultLiteralPattern.FindStringSubmatch(value); def != nil && isToggleDefault(def[1]) && !isNumericPasswordDefault(key, def[1]) {
				continue
			}
			violations = append(violations, newViolation(chartName, "secret-in-configmap", rel(root, path)+":"+key,
				fmt.Sprintf("%s is credential-like and lives in a ConfigMap template; move it to a Secret", key)))
		}
		return nil
	})

	return violations
}

// templateDocumentSeparator matches a YAML document separator line in a template
// source, alone or followed by a comment, with an LF or a CRLF line end.
var templateDocumentSeparator = regexp.MustCompile(`(?m)^---[ \t]*(#.*)?\r?$`)

// templateDocuments splits a template source into its YAML documents at the
// `---` separator lines. Template actions around a separator stay with the
// document they sit in, which is enough to read each document's kind and keys.
func templateDocuments(content string) []string {
	return templateDocumentSeparator.Split(content, -1)
}

// configMapDataKeys extracts the data-block key/value pairs of a ConfigMap
// template. It enters the block at a `data:` line and collects keys indented
// deeper than `data:`, stopping when a sibling (or shallower) section begins.
// This is a source-level scan: it sees the authored keys and their (templated)
// value text, which is sufficient to classify key names and skip flag defaults.
func configMapDataKeys(content string) map[string]string {
	keys := map[string]string{}
	inData := false
	dataIndent := 0
	for _, line := range strings.Split(content, "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" {
			continue
		}
		indent := len(line) - len(strings.TrimLeft(line, " "))

		if !inData {
			if trimmed == "data:" {
				inData = true
				dataIndent = indent
			}
			continue
		}

		// A non-template line at or below data's indentation ends the block.
		if indent <= dataIndent && !strings.HasPrefix(trimmed, "{{") {
			inData = false
			continue
		}
		if match := configMapDataKeyPattern.FindStringSubmatch(line); match != nil {
			keys[match[1]] = match[2]
		}
	}
	return keys
}

// scanValuesTemplate applies the same credential checks to values-template.yaml.
// Operator-facing placeholders (e.g. <password>, ${...}, CHANGE_ME) are allowed
// because values-template.yaml documents the keys an operator must fill, but a
// concrete credential committed there is still flagged.
func scanValuesTemplate(root, chartDir, chartName string) []violation {
	valuesPath := filepath.Join(chartDir, "values-template.yaml")
	data, err := os.ReadFile(valuesPath)
	if err != nil {
		return nil
	}

	var doc yaml.Node
	if err := yaml.Unmarshal(data, &doc); err != nil {
		return []violation{newViolation(chartName, "invalid-values-template", rel(root, valuesPath), err.Error())}
	}

	var violations []violation
	if len(doc.Content) > 0 {
		walkValues(root, chartName, valuesPath, doc.Content[0], nil, false, &violations)
	}
	return violations
}

// bitnamiInfraSubcharts lists the Bitnami subcharts whose passwords must be
// single-sourced (the app reads the subchart-generated Secret via secretKeyRef
// rather than keeping its own copy). Keyed by subchart name.
var bitnamiInfraSubcharts = map[string]bool{
	"postgresql": true,
	"mongodb":    true,
	"valkey":     true,
}

// infraKeySubchart maps an app Secret data-key to the Bitnami subchart that owns
// its credential, or "" when the key is not an infra-internal password that a
// bundled Bitnami subchart provides. Replica passwords map to postgresql.
func infraKeySubchart(key string) string {
	u := strings.ToUpper(key)
	switch {
	case strings.Contains(u, "MONGO") && strings.Contains(u, "PASSWORD"):
		return "mongodb"
	case u == "REDIS_PASSWORD" || u == "VALKEY_PASSWORD":
		return "valkey"
	case strings.Contains(u, "POSTGRES") && strings.Contains(u, "PASSWORD"):
		return "postgresql"
	case strings.HasPrefix(u, "DB_") && strings.Contains(u, "PASSWORD"):
		// e.g. DB_ONBOARDING_PASSWORD, DB_TRANSACTION_REPLICA_PASSWORD, DB_PASSWORD.
		return "postgresql"
	}
	return ""
}

// scanDualSecret flags the dual-secret hazard: an app-owned infra password that
// is `required` in a Secret template while the matching bundled Bitnami subchart
// is declared as a dependency. That co-existence means the operator must set the
// same password in two places (the app Secret and the subchart). After
// single-sourcing, the app reads the subchart Secret via secretKeyRef and the key
// carries no `required` gate, so it no longer matches this rule.
func scanDualSecret(root, chartDir, chartName string, deps []chartDependency) []violation {
	templatesDir := filepath.Join(chartDir, "templates")
	if !dirExists(templatesDir) {
		return nil
	}

	// declared maps each bundled Bitnami subchart to the values keys its
	// conditions are written against. Helm keeps an aliased subchart's values
	// under the alias, so an aliased dependency is keyed on its alias alone:
	// .Values.postgresql is unset in a chart that bundles it as auth-database.
	declared := map[string][]string{}
	for _, dep := range deps {
		name := strings.ToLower(strings.TrimSpace(dep.Name))
		if bitnamiInfraSubcharts[name] {
			key := name
			if alias := strings.ToLower(strings.TrimSpace(dep.Alias)); alias != "" {
				key = alias
			}
			declared[name] = append(declared[name], key)
		}
	}
	if len(declared) == 0 {
		return nil
	}

	var violations []violation
	_ = filepath.WalkDir(templatesDir, func(path string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return nil
		}
		base := strings.ToLower(d.Name())
		// Only inspect Secret templates (secrets.yaml, *secret*.yaml).
		if !strings.Contains(base, "secret") {
			return nil
		}
		ext := strings.ToLower(filepath.Ext(d.Name()))
		if ext != ".yaml" && ext != ".yml" {
			return nil
		}

		data, readErr := os.ReadFile(path)
		if readErr != nil {
			return nil
		}

		content := string(data)
		for _, loc := range dualSecretRequiredPattern.FindAllStringSubmatchIndex(content, -1) {
			key := content[loc[2]:loc[3]]
			sub := infraKeySubchart(key)
			if sub == "" || declared[sub] == nil {
				continue
			}
			// The standard prescribes a required gate on the external or
			// disabled path, where no subchart sources the password; only a
			// gate the bundled path also reaches keeps a second copy.
			if stack, ok := enclosingConditions(content[:loc[0]]); ok && onExternalPath(stack, sub, declared[sub]) {
				continue
			}
			violations = append(violations, newViolation(chartName, "dual-secret-infra-password", rel(root, path)+":"+key,
				fmt.Sprintf("%s is `required` while the bundled %q subchart is declared; single-source it: read the subchart Secret via secretKeyRef and drop the required gate (see https://github.com/LerianStudio/shared-workflows-public/blob/main/docs/helm-chart-standard.md#single-source-infra-secrets)", key, sub)))
		}
		return nil
	})

	return violations
}

// templateActionPattern matches one template action, {{ ... }} with optional
// trim markers, across lines; group 1 is its body.
var templateActionPattern = regexp.MustCompile(`(?s)\{\{-?\s*(.*?)\s*-?\}\}`)

// lonePathPattern matches a condition that is a single values path, such as
// .Values.global.externalPostgresDefinitions.enabled.
var lonePathPattern = regexp.MustCompile(`^\$?\.values(\.[a-z0-9_-]+)+$`)

// blockActionPattern splits a template action into its keyword and the rest,
// at a token boundary, so `if(.a)` reads as `if` and `(.a)` like Go templates.
var blockActionPattern = regexp.MustCompile(`(?s)^(if|with|range|else|end|define|block)\b\s*(.*)$`)

// templateCondition is one open if/with/range block of a template: the
// condition of the arm being read ("" in a plain else), and the conditions of
// the earlier arms of the same block, all of which were false to get here.
type templateCondition struct {
	condition string
	failed    []string
}

// normalizeCondition lowercases a condition and collapses its whitespace, so a
// condition written across lines or with tabs reads like a one-line one.
func normalizeCondition(c string) string {
	return strings.Join(strings.Fields(strings.ToLower(c)), " ")
}

// enclosingConditions replays the block actions of a template source up to a
// point and returns the blocks still open there, outermost first. A define
// block opens a frame with no condition, so its own end balances it. ok is
// false when the actions do not balance (an else or end with nothing open), and
// the caller then cannot tell which branch a line sits in.
func enclosingConditions(prefix string) (stack []templateCondition, ok bool) {
	for _, m := range templateActionPattern.FindAllStringSubmatch(prefix, -1) {
		action := blockActionPattern.FindStringSubmatch(strings.TrimSpace(m[1]))
		if action == nil {
			continue
		}
		keyword, rest := action[1], action[2]
		switch keyword {
		case "if", "with", "range":
			stack = append(stack, templateCondition{condition: normalizeCondition(rest)})
		case "define", "block":
			stack = append(stack, templateCondition{})
		case "else":
			if len(stack) == 0 {
				return nil, false
			}
			top := &stack[len(stack)-1]
			top.failed = append(top.failed, top.condition)
			top.condition = ""
			if arm := blockActionPattern.FindStringSubmatch(rest); arm != nil && (arm[1] == "if" || arm[1] == "with") {
				top.condition = normalizeCondition(arm[2])
			}
		case "end":
			if len(stack) == 0 {
				return nil, false
			}
			stack = stack[:len(stack)-1]
		}
	}
	return stack, true
}

// subchartFamilies names the words an external-database selector carries for
// each Bitnami subchart, e.g. externalPostgresDefinitions for postgresql.
var subchartFamilies = map[string][]string{
	"postgresql": {"postgres"},
	"mongodb":    {"mongo"},
	"valkey":     {"valkey", "redis"},
}

// onExternalPath reports whether the enclosing conditions place a line on the
// path where the bundled subchart does not source the password. Only exact
// forms count, each tied to the credential's own subchart (keys: the values key
// it lives under, its alias when aliased):
//   - an arm whose condition is the subchart's enabled selector negated:
//     `not <sel>` or `eq (toString <sel>) "false"`;
//   - an arm whose condition is the subchart's own external flag, or the
//     enabled flag of an external-database map of the same family
//     (.Values.global.externalPostgresDefinitions.enabled);
//   - a later arm (else, else if) of a block whose earlier condition was the
//     plain selector `<sel>` or `ne (toString <sel>) "false"`, which failed.
//
// Any other condition, a compound one included, leaves the line flagged.
func onExternalPath(conditions []templateCondition, subchart string, keys []string) bool {
	var selectors []string
	for _, key := range keys {
		selectors = append(selectors,
			".values."+key+".enabled",
			"$.values."+key+".enabled",
			`(index .values "`+key+`").enabled`,
			`(index $.values "`+key+`").enabled`,
			`index .values "`+key+`" "enabled"`,
			`index $.values "`+key+`" "enabled"`,
		)
	}
	isNegatedEnabled := func(c string) bool {
		for _, sel := range selectors {
			if c == "not "+sel || c == "not ("+sel+")" || c == `eq (tostring `+sel+`) "false"` {
				return true
			}
		}
		return false
	}
	isPlainEnabled := func(c string) bool {
		for _, sel := range selectors {
			if c == sel || c == "("+sel+")" || c == `ne (tostring `+sel+`) "false"` {
				return true
			}
		}
		return false
	}
	// An external-database selector is the subchart's own external flag
	// (`.Values.<key>.external`, or its index form for a hyphenated alias), or
	// the activation flag of an external-database map: a lone path ending in
	// `<map>.enabled`, where <map> starts with "external" and names the
	// database (global.externalPostgresDefinitions.enabled). The bare map, a
	// field under it (connection.host), and a setting of the bundled subchart
	// itself (postgresql.externalAccess, primary.networkPolicy.allowExternal)
	// are all truthy while the bundled database runs, and none counts.
	isExternalSelector := func(c string) bool {
		for _, key := range keys {
			for _, own := range []string{
				".values." + key + ".external",
				"$.values." + key + ".external",
				`(index .values "` + key + `").external`,
				`(index $.values "` + key + `").external`,
				`index .values "` + key + `" "external"`,
				`index $.values "` + key + `" "external"`,
			} {
				if c == own || c == "("+own+")" {
					return true
				}
			}
		}
		if !lonePathPattern.MatchString(c) {
			return false
		}
		segments := strings.Split(strings.TrimPrefix(c, "$"), ".")[2:]
		if len(segments) < 2 || segments[len(segments)-1] != "enabled" {
			return false
		}
		mapName := strings.ReplaceAll(segments[len(segments)-2], "-", "")
		if !strings.HasPrefix(mapName, "external") {
			return false
		}
		words := append([]string{}, subchartFamilies[subchart]...)
		for _, key := range keys {
			words = append(words, strings.ReplaceAll(key, "-", ""))
		}
		for _, w := range words {
			if strings.Contains(mapName, w) {
				return true
			}
		}
		return false
	}
	for _, frame := range conditions {
		if frame.condition != "" && (isNegatedEnabled(frame.condition) || isExternalSelector(frame.condition)) {
			return true
		}
		for _, f := range frame.failed {
			if isPlainEnabled(f) {
				return true
			}
		}
	}
	return false
}

func walkValues(root, chartName, valuesPath string, node *yaml.Node, path []string, inConfigmap bool, violations *[]violation) {
	if node == nil {
		return
	}

	switch node.Kind {
	case yaml.MappingNode:
		for i := 0; i+1 < len(node.Content); i += 2 {
			key := node.Content[i]
			value := node.Content[i+1]
			keyPath := appendPath(path, key.Value)
			keyLower := strings.ToLower(key.Value)
			nextInConfigmap := inConfigmap || keyLower == "configmap"

			if nextInConfigmap && value.Kind == yaml.ScalarNode && isSensitiveConfigKey(key.Value) {
				*violations = append(*violations, newViolation(chartName, "secret-in-configmap", yamlPath(root, valuesPath, keyPath), fmt.Sprintf("%s is credential-like and lives under configmap", strings.Join(keyPath, "."))))
			}

			if value.Kind == yaml.ScalarNode {
				checkScalarValue(root, chartName, valuesPath, key.Value, value, keyPath, nextInConfigmap, violations)
			}

			walkValues(root, chartName, valuesPath, value, keyPath, nextInConfigmap, violations)
		}
	case yaml.SequenceNode:
		for i, item := range node.Content {
			walkValues(root, chartName, valuesPath, item, appendPath(path, fmt.Sprintf("[%d]", i)), inConfigmap, violations)
		}
	}
}

func checkScalarValue(root, chartName, valuesPath, key string, value *yaml.Node, path []string, inConfigmap bool, violations *[]violation) {
	valueText := strings.TrimSpace(value.Value)
	pathText := yamlPath(root, valuesPath, path)

	if inConfigmap && credentialURLPattern.MatchString(valueText) {
		*violations = append(*violations, newViolation(chartName, "secret-in-configmap", pathText, "credential-bearing URL lives under configmap"))
	}

	classifyKey := classificationKey(key, path)

	// Intentional, documented credential defaults kept for backward compatibility are
	// exempted from the default-credential rule by the config file's
	// credential_default_waivers ("<chart>:<dotted values path>").
	credDefaultAllowed := activeWaivers.credentialDefaults[chartName+":"+strings.Join(path, ".")]

	if !credDefaultAllowed && isPasswordKey(classifyKey) && strings.EqualFold(valueText, "lerian") {
		*violations = append(*violations, newViolation(chartName, "default-credential", pathText, "published values must not default password-like keys to lerian"))
	}

	if !credDefaultAllowed && isSecretValueKey(classifyKey) && isLiteralSecretDefault(valueText) {
		*violations = append(*violations, newViolation(chartName, "default-credential", pathText, "published values must not contain non-empty defaults for secret-like keys"))
	}

	if !credDefaultAllowed && credentialURLPattern.MatchString(valueText) && strings.Contains(strings.ToLower(valueText), ":lerian@") {
		*violations = append(*violations, newViolation(chartName, "default-credential", pathText, "published values must not embed lerian in credential-bearing URLs"))
	}

	switch key {
	case "readOnlyRootFilesystem":
		if isFalse(value) {
			*violations = append(*violations, newViolation(chartName, "writable-root-filesystem", pathText, "application containers should default readOnlyRootFilesystem to true"))
		}
	case "runAsUser":
		if value.Value == "0" {
			*violations = append(*violations, newViolation(chartName, "root-user", pathText, "application containers should not default to runAsUser 0"))
		}
	case "runAsNonRoot":
		if isFalse(value) {
			*violations = append(*violations, newViolation(chartName, "run-as-root", pathText, "application containers should default runAsNonRoot to true"))
		}
	case "allowPrivilegeEscalation":
		if isTrue(value) {
			*violations = append(*violations, newViolation(chartName, "privilege-escalation", pathText, "application containers should default allowPrivilegeEscalation to false"))
		}
	}
}

// classificationKey returns the key that should drive secret-like classification
// for a scalar value. When the immediate key is a generic literal carrier (the
// groundhog2k convention of nesting the credential under a `value` field, e.g.
// authentication.erlangCookie.value or password.value), the carrier itself
// reveals nothing, so the meaningful parent key (erlangCookie, password) is used
// instead. Otherwise the immediate key is returned unchanged.
//
// Note: `secretKey` is deliberately NOT a carrier. In the single-source pattern
// (authentication.password.secretKey: RABBITMQ_DEFAULT_PASS) its value is the
// NAME of a key inside an existingSecret, never a literal credential, so it must
// keep being treated as a reference and pass classification untouched.
func classificationKey(key string, path []string) string {
	if !isGenericValueCarrier(key) {
		return key
	}
	// path ends with the immediate key; the parent is the entry before it.
	if len(path) >= 2 {
		parent := path[len(path)-2]
		if !isGenericValueCarrier(parent) {
			return parent
		}
	}
	return key
}

// isGenericValueCarrier reports whether a key is a structural wrapper that
// carries a credential literal without naming it (the groundhog2k convention of
// nesting the value under a `value` field). Such keys never classify on their
// own; the parent key holds the meaning.
func isGenericValueCarrier(key string) bool {
	return strings.ToLower(strings.NewReplacer("_", "", "-", "", ".", "").Replace(key)) == "value"
}

func isSensitiveConfigKey(key string) bool {
	lower := strings.ToLower(key)
	if strings.Contains(lower, "password") || strings.Contains(lower, "secret") || strings.Contains(lower, "private_key") || strings.Contains(lower, "client_secret") {
		return true
	}
	if lower == "api_key" || strings.HasSuffix(lower, "_api_key") {
		return true
	}
	if lower == "token" || strings.HasSuffix(lower, "_token") || strings.Contains(lower, "_token_") {
		return !strings.Contains(lower, "refresh_interval")
	}
	return false
}

func isPasswordKey(key string) bool {
	lower := strings.ToLower(key)
	// Word-boundary semantics: a bare HasSuffix "pass" would match compass/bypass.
	// Only the abbreviation "pass" used as a whole word (exact or "_pass" suffix)
	// or a key containing "password" is treated as a password key.
	return strings.Contains(lower, "password") || strings.HasSuffix(lower, "_pass") || lower == "pass"
}

// isTemplateSecretKey classifies a template data-key (e.g. POSTGRES_PASSWORD,
// LCRYPTO_HASH_SECRET_KEY, MIDAZ_CLIENT_SECRET) as credential-bearing. Unlike
// isSecretValueKey (which scans values.yaml and must ignore *references* to
// secret objects), this targets the actual Secret data payload, so it does NOT
// exclude `*_SECRET_KEY` crypto-material keys. It still skips keys that merely
// point at an external secret (existingSecret, secretName, secretKeyRef).
func isTemplateSecretKey(key string) bool {
	normalized := strings.NewReplacer("_", "", "-", "", ".", "").Replace(strings.ToLower(key))

	// References to external secret objects, not the secret value itself.
	if strings.Contains(normalized, "existingsecret") ||
		strings.Contains(normalized, "secretname") ||
		strings.Contains(normalized, "secretkeyref") ||
		strings.HasSuffix(normalized, "secretkeyname") ||
		strings.HasSuffix(normalized, "passwordkey") ||
		normalized == "automountserviceaccounttoken" {
		return false
	}

	if strings.Contains(normalized, "password") ||
		strings.HasSuffix(normalized, "pass") ||
		strings.Contains(normalized, "privatekey") ||
		strings.Contains(normalized, "secret") ||
		strings.Contains(normalized, "apikey") ||
		strings.Contains(normalized, "accesskey") ||
		strings.Contains(normalized, "erlang") ||
		strings.Contains(normalized, "cookie") {
		return true
	}
	if normalized == "token" || strings.HasSuffix(normalized, "token") {
		return !strings.Contains(normalized, "refresh") && !strings.Contains(normalized, "lifetime")
	}
	return false
}

// isCredentialLikeDefault reports whether a `| default "X"` literal looks like a
// real credential rather than a boolean/numeric flag or an operator
// placeholder. Booleans and numbers (e.g. `| default "false"`, `| default "5"`)
// are config toggles that happen to live on a token-shaped key and must not be
// flagged.
func isCredentialLikeDefault(value string) bool {
	value = strings.TrimSpace(value)
	if value == "" {
		return false
	}
	if isOperatorPlaceholder(value) {
		return false
	}
	lower := strings.ToLower(value)
	if lower == "true" || lower == "false" || lower == "null" || lower == "nil" {
		return false
	}
	if _, err := strconv.ParseFloat(value, 64); err == nil {
		return false
	}
	return true
}

// isToggleDefault reports whether a `| default "X"` literal is a boolean, null or
// numeric flag, the shape of a config toggle that happens to sit on a
// credential-shaped key (API_KEY_ENABLED, MOCK_TOKEN). An empty default is not
// one: it is the slot an operator's credential fills.
func isToggleDefault(value string) bool {
	value = strings.TrimSpace(value)
	if value == "" {
		return false
	}
	switch strings.ToLower(value) {
	case "true", "false", "null", "nil":
		return true
	}
	_, err := strconv.ParseFloat(value, 64)
	return err == nil
}

// isNumericPasswordDefault reports whether a numeric `| default "X"` literal sits
// on a password key. isCredentialLikeDefault reads a number as a toggle, which
// holds for a token- or key-shaped flag (MOCK_TOKEN | default "0") but not for a
// password: POSTGRES_PASSWORD | default "123456" publishes a credential, and the
// same literal in values.yaml is already flagged.
func isNumericPasswordDefault(key, value string) bool {
	value = strings.TrimSpace(value)
	if value == "" || !isPasswordKeyAnySpelling(key) {
		return false
	}
	_, err := strconv.ParseFloat(value, 64)
	return err == nil
}

// isPasswordKeyAnySpelling reports whether a key names a password: it contains
// "password", or ends in "pass" as a word of its own, after a separator
// (DB_PASS, db-pass, DB.PASS), as a camelCase word (dbPass), or alone. A word
// that merely ends in those letters (CACHE_BYPASS, NAV_COMPASS) is not one.
func isPasswordKeyAnySpelling(key string) bool {
	lower := strings.ToLower(key)
	if strings.Contains(lower, "password") || lower == "pass" {
		return true
	}
	for _, sep := range []string{"_", "-", "."} {
		if strings.HasSuffix(lower, sep+"pass") {
			return true
		}
	}
	return len(key) > 4 && strings.HasSuffix(key, "Pass")
}

func isSecretValueKey(key string) bool {
	normalized := strings.NewReplacer("_", "", "-", "", ".", "").Replace(strings.ToLower(key))
	// A *secretkey key is the secret itself (LCRYPTO_ENCRYPT_SECRET_KEY,
	// seaweedSecretKey). Only the bare secretKey, the field of a secretKeyRef, is
	// exempt; a prefixed reference (caSecretKey: "ca.crt") cannot be told apart by
	// its name and takes a credential_default_waivers entry.
	if normalized == "automountserviceaccounttoken" || strings.Contains(normalized, "secretname") || strings.Contains(normalized, "existingsecret") || normalized == "secretkey" || strings.HasSuffix(normalized, "passwordkey") {
		return false
	}
	if strings.Contains(normalized, "password") || strings.HasSuffix(normalized, "pass") || strings.Contains(normalized, "privatekey") || strings.Contains(normalized, "clientsecret") || strings.HasSuffix(normalized, "secretkey") {
		return true
	}
	// erlangCookie / *-cookie carry the RabbitMQ clustering secret.
	if strings.Contains(normalized, "erlang") || strings.Contains(normalized, "cookie") {
		return true
	}
	if normalized == "secret" || strings.HasSuffix(normalized, "secret") {
		return true
	}
	if normalized == "token" || strings.HasSuffix(normalized, "token") || strings.Contains(normalized, "token") && !strings.Contains(normalized, "refresh") && !strings.Contains(normalized, "lifetime") {
		return true
	}
	return normalized == "apikey" || strings.HasSuffix(normalized, "apikey")
}

func isLiteralSecretDefault(value string) bool {
	value = strings.TrimSpace(value)
	if value == "" {
		return false
	}
	return !isOperatorPlaceholder(value)
}

// isOperatorPlaceholder reports whether a value is an obvious fill-me-in
// placeholder rather than a concrete credential. These are acceptable in
// values-template.yaml (and harmless in values.yaml) because they cannot
// authenticate against anything.
func isOperatorPlaceholder(value string) bool {
	value = strings.TrimSpace(value)
	if value == "" {
		return true
	}
	// Template/interpolation expressions: ${...}, {{ ... }}.
	if strings.HasPrefix(value, "${") || strings.HasPrefix(value, "{{") {
		return true
	}
	// Angle-bracket placeholders: <password>, <your-token>.
	if strings.HasPrefix(value, "<") && strings.HasSuffix(value, ">") {
		return true
	}
	lower := strings.ToLower(value)
	for _, marker := range []string{"changeme", "change_me", "change-me", "placeholder", "replace_me", "replace-me", "your-", "your_", "<", ">"} {
		if strings.Contains(lower, marker) {
			return true
		}
	}
	return false
}

func isFalse(node *yaml.Node) bool {
	return strings.EqualFold(node.Value, "false")
}

func isTrue(node *yaml.Node) bool {
	return strings.EqualFold(node.Value, "true")
}

func appendPath(path []string, value string) []string {
	next := make([]string, 0, len(path)+1)
	next = append(next, path...)
	next = append(next, value)
	return next
}

func yamlPath(root, filePath string, path []string) string {
	if len(path) == 0 {
		return rel(root, filePath)
	}
	return rel(root, filePath) + ":" + strings.Join(path, ".")
}

func readBaselineViolations(path string) ([]violation, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read baseline: %w", err)
	}

	var baseline baselineFile
	if err := yaml.Unmarshal(data, &baseline); err != nil {
		return nil, fmt.Errorf("parse baseline: %w", err)
	}
	sortViolations(baseline.Violations)
	return baseline.Violations, nil
}

func writeBaselineFile(path string, violations []violation) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}

	out, err := yaml.Marshal(baselineFile{Violations: violations})
	if err != nil {
		return err
	}

	return os.WriteFile(path, out, 0o644)
}

// Baseline matching counts and includes the reason: chart, rule and path do not make
// a violation unique (one README can miss several Chart Contract fragments, one values
// file can carry several credential defaults under the same path), so each baseline
// entry accepts exactly one current violation with the same chart, rule, path and
// reason, and each current violation consumes one entry. Without the reason, fixing
// fragment A and dropping fragment B would trade one for the other unnoticed.
func diffViolations(violations, baseline []violation) []violation {
	remaining := violationCounts(baseline)
	var missing []violation
	for _, item := range violations {
		if remaining[item.matchKey()] > 0 {
			remaining[item.matchKey()]--
			continue
		}
		missing = append(missing, item)
	}
	return missing
}

func staleViolations(violations, baseline []violation) []violation {
	remaining := violationCounts(violations)
	var stale []violation
	for _, item := range baseline {
		if remaining[item.matchKey()] > 0 {
			remaining[item.matchKey()]--
			continue
		}
		stale = append(stale, item)
	}
	sortViolations(stale)
	return stale
}

func violationCounts(violations []violation) map[string]int {
	counts := make(map[string]int, len(violations))
	for _, item := range violations {
		counts[item.matchKey()]++
	}
	return counts
}

func (v violation) key() string {
	return v.Chart + "|" + v.Rule + "|" + v.Path
}

// matchKey is what the baseline comparison matches on: key plus the reason.
func (v violation) matchKey() string {
	return v.key() + "|" + v.Reason
}

func newViolation(chart, rule, path, reason string) violation {
	return violation{Chart: chart, Rule: rule, Path: filepath.ToSlash(path), Reason: reason}
}

func sortViolations(violations []violation) {
	sort.Slice(violations, func(i, j int) bool {
		if violations[i].Chart != violations[j].Chart {
			return violations[i].Chart < violations[j].Chart
		}
		if violations[i].Rule != violations[j].Rule {
			return violations[i].Rule < violations[j].Rule
		}
		return violations[i].Path < violations[j].Path
	})
}

func printSummary(violations, unbaselined, stale []violation) {
	fmt.Printf("helm chart standard: %d current violation(s), %d unbaselined, %d stale baseline entries\n", len(violations), len(unbaselined), len(stale))
}

func printStrictSummary(violations, baseline []violation) {
	fmt.Printf("helm chart standard strict: %d current violation(s), %d baseline entries\n", len(violations), len(baseline))
}

func printRuleSummary(title string, violations []violation) {
	if len(violations) == 0 {
		return
	}

	counts := map[string]int{}
	var rules []string
	for _, item := range violations {
		if counts[item.Rule] == 0 {
			rules = append(rules, item.Rule)
		}
		counts[item.Rule]++
	}
	sort.Strings(rules)

	fmt.Println(title + ":")
	for _, rule := range rules {
		fmt.Printf("- %s: %d\n", rule, counts[rule])
	}
}

func printViolations(title string, violations []violation) {
	if len(violations) == 0 {
		return
	}
	fmt.Println(title + ":")
	for _, item := range violations {
		fmt.Printf("- %s %s %s: %s\n", item.Chart, item.Rule, item.Path, item.Reason)
	}
}

func isLibraryChart(chartDir string) bool {
	data, err := os.ReadFile(filepath.Join(chartDir, "Chart.yaml"))
	if err != nil {
		return false
	}
	var c chartYAML
	if err := yaml.Unmarshal(data, &c); err != nil {
		return false
	}
	return c.Type == "library"
}

func buildRenderGate(root string, chartSelection map[string]bool, sampleValuesDir string) ([]renderRow, error) {
	rows, err := buildRenderRows(root, chartSelection, sampleValuesDir)
	if err != nil {
		return nil, err
	}
	if len(chartSelection) > 0 {
		for _, row := range rows {
			delete(chartSelection, row.Chart)
		}
		if len(chartSelection) > 0 {
			var missing []string
			for chart := range chartSelection {
				missing = append(missing, chart)
			}
			sort.Strings(missing)
			return nil, fmt.Errorf("unknown chart(s): %s", strings.Join(missing, ", "))
		}
	}
	return rows, nil
}

func buildRenderRows(root string, chartSelection map[string]bool, sampleValuesDir string) ([]renderRow, error) {
	chartDirs, err := chartDirectories(root)
	if err != nil {
		return nil, err
	}

	var rows []renderRow
	for _, chartDir := range chartDirs {
		chartName := filepath.Base(chartDir)
		if chartSelection != nil && !chartSelection[chartName] {
			continue
		}
		row := renderRow{Chart: chartName}

		// Library charts are not installable (helm template fails); their helpers
		// are exercised through the consumer charts, so skip the render gate.
		if isLibraryChart(chartDir) {
			row.Status = "ok"
			row.Class = "skipped-library"
			row.Detail = "library chart — not installable; helpers validated via consumer charts"
			rows = append(rows, row)
			continue
		}

		deps, err := chartDependencies(chartDir)
		if err != nil {
			return nil, err
		}

		tmpRoot, err := os.MkdirTemp("", "helm-chart-render-*")
		if err != nil {
			return nil, err
		}
		tmpChart := filepath.Join(tmpRoot, chartName)
		if err := copyDir(chartDir, tmpChart); err != nil {
			_ = os.RemoveAll(tmpRoot)
			return nil, err
		}

		// Local library dependencies referenced via `file://<relpath>` (a
		// sibling library chart) live outside the copied chart, so `helm dependency
		// build` cannot resolve them in the isolated temp workspace. Materialize
		// each such sibling at the same relative location so the file:// path
		// resolves exactly as it does in the source tree.
		if err := materializeLocalDependencies(root, chartDir, tmpRoot, tmpChart, deps); err != nil {
			_ = os.RemoveAll(tmpRoot)
			return nil, err
		}

		helmEnv, err := isolatedHelmEnv(tmpRoot)
		if err != nil {
			_ = os.RemoveAll(tmpRoot)
			return nil, err
		}

		if out, err := retryHelm(func() (string, error) {
			return addDependencyRepositories(tmpChart, tmpRoot, helmEnv)
		}); err != nil {
			row.Status = "fail"
			row.Class = "missing-dependency"
			row.Detail = oneLine(out)
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		if out, err := retryHelm(func() (string, error) {
			return runHelmWithEnv(tmpRoot, helmEnv, "dependency", "build", tmpChart)
		}); err != nil {
			row.Status = "fail"
			row.Class = "missing-dependency"
			row.Detail = oneLine(out)
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		// The render assertions assume the release lands in "default" (the
		// ServiceAccount namespace check), so the render is pinned there instead of
		// taking HELM_NAMESPACE or a local kube context. The collapse renders reuse
		// these arguments from index 3.
		templateArgs := []string{"template", chartName, tmpChart, "--namespace", "default"}
		hasFixture := false
		if sampleValuesDir != "" {
			sampleValuesPath := filepath.Join(sampleValuesDir, chartName+".yaml")
			if fileExists(sampleValuesPath) {
				hasFixture = true
				templateArgs = append(templateArgs, "--values", sampleValuesPath)
				row.Detail = "using sample values " + rel(root, sampleValuesPath)
			} else {
				row.Detail = "using default values"
			}
		}

		normalOut, normalManifest, err := runHelmTemplate(tmpRoot, helmEnv, templateArgs...)
		if err != nil {
			row.Status = "fail"
			row.Class = classifyTemplateFailure(normalOut)
			detail := oneLine(normalOut)
			// M2: make the fixture-coupling explicit. When a chart needs
			// operator-provided values (required/fail gate) but no fixture
			// exists for it, surface that the fixture is missing rather than
			// leaving the maintainer to guess why the render gate is red.
			if sampleValuesDir != "" && !hasFixture && row.Class == "required-value" {
				detail = "missing render fixture " + rel(root, filepath.Join(sampleValuesDir, chartName+".yaml")) + "; " + detail
			}
			if row.Detail != "" {
				row.Detail += "; " + detail
			} else {
				row.Detail = detail
			}
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		// Every assertion below decodes the render one document at a time and
		// skips what it cannot read, so a document yaml.v3 refuses (Helm accepts
		// a duplicated mapping key) would drop out of all of them and the chart
		// would still report render-ok. Refuse the render instead. This check
		// and every assertion below read stdout alone: a warning helm logs to
		// stderr is not a manifest, and one holding a "---" would otherwise
		// move stripNonManifest's start into the warning.
		if _, err := decodeManifests(normalManifest); err != nil {
			row.Status = "fail"
			row.Class = "undecodable-manifest"
			row.Detail = appendDetail(row.Detail, "release "+chartName+": "+oneLine(err.Error()))
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		// H1: dangling-secretKeyRef assertion on the normal render.
		if msg := danglingSecretRefMessage(normalManifest); msg != "" {
			row.Status = "fail"
			row.Class = "dangling-secret-ref"
			row.Detail = appendDetail(row.Detail, "release "+chartName+": "+msg)
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		// A chart that pins its own namespace renders into two at once here: the
		// pinned one and whatever helm was given. This assertion catches a
		// workload that landed in one while its ServiceAccount landed in the
		// other, which no `helm template` exit code reports and which stops the
		// pod being created at all. The renders above pass no -n, so "default"
		// is the namespace an unset metadata.namespace resolves to.
		if msg := serviceAccountNamespaceMessage(normalManifest, "default"); msg != "" {
			row.Status = "fail"
			row.Class = "service-account-namespace"
			row.Detail = appendDetail(row.Detail, "release "+chartName+": "+msg)
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		if msg := healthPortExposureMessage(normalManifest); msg != "" {
			row.Status = "fail"
			row.Class = "health-port-exposure"
			row.Detail = appendDetail(row.Detail, "release "+chartName+": "+msg)
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		// H1: Bitnami release-name collapse. When the release name equals a
		// bundled Bitnami subchart name (or alias), common.names.dependency.fullname
		// collapses <release>-<subchart> to just <subchart>; any app helper that
		// hardcodes <release>-<subchart> instead would then reference a Secret that
		// no longer exists. Render once per Bitnami dependency under that release
		// name and re-run the dangling-ref assertion to catch that whole bug class.
		collapseDetail, collapseClass, collapseFailed := runCollapseRenders(tmpRoot, tmpChart, helmEnv, chartName, bitnamiReleaseNames(chartName, deps), templateArgs)
		if collapseFailed {
			row.Status = "fail"
			row.Class = collapseClass
			row.Detail = appendDetail(row.Detail, collapseDetail)
			rows = append(rows, row)
			_ = os.RemoveAll(tmpRoot)
			continue
		}

		row.Status = "ok"
		row.Class = "render-ok"
		successDetail := "helm dependency build and helm template succeeded"
		if collapseDetail != "" {
			successDetail += "; " + collapseDetail
		}
		row.Detail = appendDetail(row.Detail, successDetail)
		rows = append(rows, row)
		_ = os.RemoveAll(tmpRoot)
	}

	return rows, nil
}

// appendDetail joins a new detail fragment onto an existing row detail with a
// "; " separator, matching the existing render-row detail formatting.
func appendDetail(existing, detail string) string {
	if existing == "" {
		return detail
	}
	return existing + "; " + detail
}

// bitnamiReleaseNames returns the release names that trigger the Bitnami
// release-name collapse for a chart: one per bundled Bitnami subchart, using the
// dependency alias when set (the alias is what common.names.dependency.fullname
// keys on) and the subchart name otherwise. The chart's own name is excluded
// because the normal render already exercises release == chartName.
func bitnamiReleaseNames(chartName string, deps []chartDependency) []string {
	seen := map[string]bool{}
	var names []string
	for _, dep := range deps {
		if !bitnamiInfraSubcharts[strings.ToLower(strings.TrimSpace(dep.Name))] {
			continue
		}
		release := strings.TrimSpace(dep.Alias)
		if release == "" {
			release = strings.TrimSpace(dep.Name)
		}
		if release == "" || release == chartName || seen[release] {
			continue
		}
		seen[release] = true
		names = append(names, release)
	}
	sort.Strings(names)
	return names
}

// runCollapseRenders renders the chart once per collapse release name and runs
// the dangling-ref assertions on each. It returns a one-line detail describing
// the renders performed (or the first failure), the failure class for that
// failure, and whether any render failed. A host that resolves nowhere is not a
// dangling Secret, so the two carry different classes: reading "secret" in the
// summary column sends whoever triages it looking for the wrong thing.
func runCollapseRenders(tmpRoot, tmpChart string, env []string, chartName string, releaseNames []string, baseArgs []string) (string, string, bool) {
	if len(releaseNames) == 0 {
		return "", "", false
	}
	for _, release := range releaseNames {
		args := append([]string{"template", release, tmpChart}, baseArgs[3:]...)
		out, manifest, err := runHelmTemplate(tmpRoot, env, args...)
		if err != nil {
			return fmt.Sprintf("collapse render (release %q) failed: %s", release, oneLine(out)), classifyTemplateFailure(out), true
		}
		if _, err := decodeManifests(manifest); err != nil {
			return fmt.Sprintf("collapse render (release %q): %s", release, oneLine(err.Error())), "undecodable-manifest", true
		}
		if msg := danglingSecretRefMessage(manifest); msg != "" {
			return fmt.Sprintf("collapse render (release %q): %s", release, msg), "dangling-secret-ref", true
		}
		if msg := danglingCollapseHostMessage(manifest, release, chartName); msg != "" {
			return fmt.Sprintf("collapse render (release %q): %s", release, msg), "dangling-host-ref", true
		}
	}
	return fmt.Sprintf("collapse renders passed for release name(s) %s", strings.Join(releaseNames, ", ")), "", false
}

// chartDependencies reads the dependency list from a chart's Chart.yaml.
func chartDependencies(chartDir string) ([]chartDependency, error) {
	data, err := os.ReadFile(filepath.Join(chartDir, "Chart.yaml"))
	if err != nil {
		return nil, err
	}
	var chart chartYAML
	if err := yaml.Unmarshal(data, &chart); err != nil {
		return nil, err
	}
	return chart.Dependencies, nil
}

// danglingSecretRefMessage parses rendered multi-document Helm output, collects
// the names of every rendered Secret and every secret reference (secretKeyRef,
// envFrom.secretRef, volume.secret.secretName), and returns a non-empty message
// when a reference points at a Secret that is neither rendered in the release nor
// listed in the config file's external_secrets. This is the H1 assertion: a release-name collapse
// (or any helper drift) that makes an app point at a Secret the subchart renders
// under a different name shows up here as a dangling reference.
func danglingSecretRefMessage(rendered string) string {
	rendered = stripNonManifest(rendered)
	secretNames := map[string]bool{}
	refs := map[string]bool{}

	dec := yaml.NewDecoder(strings.NewReader(rendered))
	for {
		var doc yaml.Node
		if err := dec.Decode(&doc); err != nil {
			if err == io.EOF {
				break
			}
			// A non-fatal decode error on one document should not mask the rest;
			// stop scanning rather than crash the gate.
			break
		}
		var m map[string]interface{}
		if err := doc.Decode(&m); err != nil || m == nil {
			continue
		}
		if kind, _ := m["kind"].(string); kind == "Secret" {
			if name := nestedString(m, "metadata", "name"); name != "" {
				secretNames[name] = true
			}
		}
		collectSecretRefs(m, refs)
	}

	var missing []string
	for ref := range refs {
		if ref == "" || secretNames[ref] || activeWaivers.externalSecrets[ref] {
			continue
		}
		missing = append(missing, ref)
	}
	if len(missing) == 0 {
		return ""
	}
	sort.Strings(missing)
	return "secret reference(s) point at non-rendered Secret(s): " + strings.Join(missing, ", ")
}

// serviceAccountNamespaceMessage returns a non-empty message when a rendered
// workload names a ServiceAccount that the same release renders into a
// different namespace from the workload itself.
//
// A ServiceAccount is namespaced, so the kubelet resolves it in the workload's
// own namespace and nowhere else. A chart that pins its workloads to a fixed
// namespace and leaves its ServiceAccount on the release namespace therefore
// renders, installs, reports STATUS: deployed, and then never creates a pod:
// the ReplicaSet fails admission with "serviceaccount not found", where nobody
// looks. A missing namespace on both
// sides is fine, since both then take the release namespace.
//
// A ServiceAccount this release does not render is left alone: it is either
// "default" or provisioned out of band, and this gate has nothing to say about
// either.
//
// releaseNamespace is what an unset metadata.namespace resolves to, and it has
// to be supplied rather than assumed: a chart that writes .Release.Namespace on
// one side and nothing on the other agrees with itself in every install, and
// reading that as a mismatch is a false positive.
func serviceAccountNamespaceMessage(rendered, releaseNamespace string) string {
	rendered = stripNonManifest(rendered)
	saNamespaces := map[string]map[string]bool{}
	type workload struct{ kind, name, namespace, account string }
	var workloads []workload

	dec := yaml.NewDecoder(strings.NewReader(rendered))
	for {
		var doc yaml.Node
		if err := dec.Decode(&doc); err != nil {
			break
		}
		var m map[string]interface{}
		if err := doc.Decode(&m); err != nil || m == nil {
			continue
		}
		kind, _ := m["kind"].(string)
		name := nestedString(m, "metadata", "name")
		namespace := nestedString(m, "metadata", "namespace")
		if namespace == "" {
			namespace = releaseNamespace
		}
		if kind == "ServiceAccount" {
			if name != "" {
				if saNamespaces[name] == nil {
					saNamespaces[name] = map[string]bool{}
				}
				saNamespaces[name][namespace] = true
			}
			continue
		}
		// Read the account off any pod template, however deeply nested (a
		// CronJob carries two levels), rather than naming every workload kind.
		if account := findServiceAccountName(m); account != "" {
			workloads = append(workloads, workload{kind, name, namespace, account})
		}
	}

	seen := map[string]bool{}
	var missing []string
	for _, w := range workloads {
		rendered, ok := saNamespaces[w.account]
		if !ok || rendered[w.namespace] {
			continue
		}
		var namespaces []string
		for ns := range rendered {
			namespaces = append(namespaces, ns)
		}
		sort.Strings(namespaces)
		entry := fmt.Sprintf("%s/%s in %s uses ServiceAccount %q, rendered in %s",
			w.kind, w.name, w.namespace, w.account, strings.Join(namespaces, ", "))
		if seen[entry] {
			continue
		}
		seen[entry] = true
		missing = append(missing, entry)
	}
	if len(missing) == 0 {
		return ""
	}
	sort.Strings(missing)
	return "ServiceAccount(s) rendered outside the namespace of the workload using them: " + strings.Join(missing, "; ")
}

// findServiceAccountName returns the first serviceAccountName found anywhere in
// a decoded manifest, which is the pod spec's in every workload kind.
func findServiceAccountName(node interface{}) string {
	switch v := node.(type) {
	case map[string]interface{}:
		if account, ok := v["serviceAccountName"].(string); ok && account != "" {
			return account
		}
		keys := make([]string, 0, len(v))
		for key := range v {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		for _, key := range keys {
			if account := findServiceAccountName(v[key]); account != "" {
				return account
			}
		}
	case []interface{}:
		for _, child := range v {
			if account := findServiceAccountName(child); account != "" {
				return account
			}
		}
	}
	return ""
}

// collapseHostPattern matches an in-cluster Service FQDN
// (<name>.<namespace>.svc.cluster.local) anywhere inside a rendered value, so a
// host written bare and a host written inside a URL are read the same way.
// Group 1 is the Service name, group 2 its namespace.
var collapseHostPattern = regexp.MustCompile(`([a-z0-9][a-z0-9.-]*?)\.([a-z0-9][a-z0-9-]*)\.svc\.cluster\.local`)

var statefulSetPodName = regexp.MustCompile(`-[0-9]+$`)

// danglingCollapseHostMessage is the second half of the H1 assertion, for hosts
// rather than Secret references. It returns a non-empty message when a rendered
// value names an in-cluster Service FQDN built from the release name that the
// same render does not create.
//
// Both places a chart writes a host are read: ConfigMap data, and container env
// entries with a literal value. The second is not hypothetical: a chart can
// build the same wrong host in a Job's env as in its ConfigMap, and a
// ConfigMap-only scan would call that fixed once half of it was.
//
// Only the collapse renders call it, which is what keeps it narrow: there the
// release name IS a bundled subchart name, so a host starting with it is the
// chart addressing its own bundled datastore, and the only question is whether
// the helper honoured the collapse or rebuilt "<release>-<subchart>" by hand. An
// ordinary cross-release FQDN (a sibling product in its own namespace) does not
// start with the release name and is left alone.
func danglingCollapseHostMessage(rendered, release, chartName string) string {
	rendered = stripNonManifest(rendered)
	// Keyed "<name>.<namespace>": a Service of the right name in the wrong
	// namespace is still a host that resolves nowhere, and that half of the bug
	// is what a name-only set would hide. A Service rendered without an explicit
	// namespace takes whichever one helm is given, which the caller does not pass
	// here, so it is recorded under every namespace instead of guessed at.
	serviceKeys := map[string]bool{}
	serviceNamesAnyNamespace := map[string]bool{}
	type configValue struct{ key, value string }
	var configValues []configValue

	dec := yaml.NewDecoder(strings.NewReader(rendered))
	for {
		var doc yaml.Node
		if err := dec.Decode(&doc); err != nil {
			// EOF or a decode error: stop scanning rather than crash the gate,
			// matching danglingSecretRefMessage.
			break
		}
		var m map[string]interface{}
		if err := doc.Decode(&m); err != nil || m == nil {
			continue
		}
		switch kind, _ := m["kind"].(string); kind {
		case "Service":
			if name := nestedString(m, "metadata", "name"); name != "" {
				if ns := nestedString(m, "metadata", "namespace"); ns != "" {
					serviceKeys[name+"."+ns] = true
				} else {
					serviceNamesAnyNamespace[name] = true
				}
			}
		case "ConfigMap":
			data, _ := m["data"].(map[string]interface{})
			for key, value := range data {
				if s, ok := value.(string); ok {
					configValues = append(configValues, configValue{key, s})
				}
			}
		default:
			for _, e := range collectLiteralEnv(m) {
				configValues = append(configValues, configValue{e[0], e[1]})
			}
		}
	}

	seen := map[string]bool{}
	var missing []string
	for _, cv := range configValues {
		for _, match := range collapseHostPattern.FindAllStringSubmatch(cv.value, -1) {
			name, namespace := match[1], match[2]
			if !strings.HasPrefix(name, release) {
				continue
			}
			if serviceKeys[name+"."+namespace] || serviceNamesAnyNamespace[name] {
				continue
			}
			// A StatefulSet pod behind a headless Service: <sts>-<ordinal>.<svc>.
			if pod, svc, ok := strings.Cut(name, "."); ok && statefulSetPodName.MatchString(pod) &&
				(serviceKeys[svc+"."+namespace] || serviceNamesAnyNamespace[svc]) {
				continue
			}
			// A known defect, queued for its chart's own fix through the config
			// file's dangling_host_waivers ("<chart>:<KEY>"). The waiver is per
			// key, so any other host in the same chart is still asserted.
			if activeWaivers.danglingHosts[chartName+":"+cv.key] {
				continue
			}
			entry := cv.key + "=" + match[0]
			if seen[entry] {
				continue
			}
			seen[entry] = true
			missing = append(missing, entry)
		}
	}
	if len(missing) == 0 {
		return ""
	}
	sort.Strings(missing)
	return "rendered host(s) point at non-rendered Service(s): " + strings.Join(missing, ", ")
}

// collectLiteralEnv walks a decoded manifest and returns every container env
// entry written as a literal value, as {name, value} pairs. An entry sourcing a
// Secret, a ConfigMap or a field carries no value and is skipped; the dangling
// Secret assertion covers those. Every `env:` list is read wherever it sits, so
// an init container, a Job's pod template and a CronJob's doubly nested one are
// all included without this having to name each shape.
func collectLiteralEnv(node interface{}) [][2]string {
	var out [][2]string
	var walk func(interface{})
	walk = func(n interface{}) {
		switch v := n.(type) {
		case map[string]interface{}:
			if entries, ok := v["env"].([]interface{}); ok {
				for _, entry := range entries {
					m, ok := entry.(map[string]interface{})
					if !ok {
						continue
					}
					name, _ := m["name"].(string)
					value, _ := m["value"].(string)
					if name != "" && value != "" {
						out = append(out, [2]string{name, value})
					}
				}
			}
			for _, child := range v {
				walk(child)
			}
		case []interface{}:
			for _, child := range v {
				walk(child)
			}
		}
	}
	walk(node)
	return out
}

// decodeManifests returns every object in a rendered manifest stream. A document
// the decoder rejects is reported rather than read as the end of the stream:
// swallowing it truncates the list, and the assertions built on that list then
// pass while asserting nothing. A document that does not decode into an object
// (a sequence, a scalar, or a mapping with a duplicated key, which Helm accepts
// and yaml.v3 refuses) is reported for the same reason.
func decodeManifests(rendered string) ([]map[string]interface{}, error) {
	var docs []map[string]interface{}
	dec := yaml.NewDecoder(strings.NewReader(stripNonManifest(rendered)))
	for n := 1; ; n++ {
		var doc yaml.Node
		err := dec.Decode(&doc)
		if errors.Is(err, io.EOF) {
			return docs, nil
		}
		if err != nil {
			return nil, fmt.Errorf("rendered document %d cannot be decoded: %w", n, err)
		}
		// Measured against gopkg.in/yaml.v3: an empty document, one holding
		// only comments, and an explicit null all decode WITHOUT an error into
		// a nil map, and a manifest stream is full of them.
		var m map[string]interface{}
		if err := doc.Decode(&m); err != nil {
			return nil, fmt.Errorf("rendered document %d%s cannot be decoded as an object: %w", n, documentIdentity(&doc), err)
		}
		if m == nil {
			continue
		}
		docs = append(docs, m)
	}
}

// documentIdentity names a document by its kind and metadata.name when the node
// tree carries them, so a failure points at the object rather than at an index.
func documentIdentity(doc *yaml.Node) string {
	root := doc
	if root.Kind == yaml.DocumentNode && len(root.Content) > 0 {
		root = root.Content[0]
	}
	if root.Kind != yaml.MappingNode {
		return ""
	}
	// An alias node's Value is the anchor's name; its target holds the value.
	resolve := func(n *yaml.Node) *yaml.Node {
		for n != nil && n.Kind == yaml.AliasNode {
			n = n.Alias
		}
		return n
	}
	var kind, name string
	for i := 0; i+1 < len(root.Content); i += 2 {
		switch root.Content[i].Value {
		case "kind":
			kind = resolve(root.Content[i+1]).Value
		case "metadata":
			meta := resolve(root.Content[i+1])
			for j := 0; j+1 < len(meta.Content); j += 2 {
				if meta.Content[j].Value == "name" {
					name = resolve(meta.Content[j+1]).Value
				}
			}
		}
	}
	if kind == "" && name == "" {
		return ""
	}
	// Ahead of the decoder's reason, which can be long (yaml.v3 joins every
	// duplicate key of a document), and capped so a long name cannot push the
	// reason out of the one-line failure row either.
	id := kind + "/" + name
	if len(id) > 80 {
		id = id[:80] + "..."
	}
	return " (" + id + ")"
}

// stripNonManifest drops leading non-YAML banner lines (helm warnings, NOTES)
// that helm template can emit on stderr-merged output, keeping only manifest
// documents so the YAML decoder does not choke.
func stripNonManifest(rendered string) string {
	idx := strings.Index(rendered, "---")
	if idx <= 0 {
		return rendered
	}
	// Keep everything from the first document separator; if the output starts
	// with a manifest (no leading separator) we already returned it above.
	return rendered[idx:]
}

// collectSecretRefs recursively walks a decoded manifest, recording the Secret
// names referenced via secretKeyRef.name, envFrom[].secretRef.name,
// volumes[].secret.secretName, and projected.sources[].secret.name.
func collectSecretRefs(node interface{}, refs map[string]bool) {
	switch v := node.(type) {
	case map[string]interface{}:
		if ref, ok := v["secretKeyRef"].(map[string]interface{}); ok {
			if name, _ := ref["name"].(string); name != "" {
				refs[name] = true
			}
		}
		if ref, ok := v["secretRef"].(map[string]interface{}); ok {
			if name, _ := ref["name"].(string); name != "" {
				refs[name] = true
			}
		}
		if ref, ok := v["secret"].(map[string]interface{}); ok {
			if name, _ := ref["secretName"].(string); name != "" { // volume secret
				refs[name] = true
			}
			if name, _ := ref["name"].(string); name != "" { // projected volume source secret
				refs[name] = true
			}
		}
		for _, child := range v {
			collectSecretRefs(child, refs)
		}
	case []interface{}:
		for _, child := range v {
			collectSecretRefs(child, refs)
		}
	}
}

// nestedString returns the string at a nested map path, or "" if any segment is
// missing or not the expected type.
func nestedString(m map[string]interface{}, keys ...string) string {
	cur := interface{}(m)
	for _, k := range keys {
		asMap, ok := cur.(map[string]interface{})
		if !ok {
			return ""
		}
		cur = asMap[k]
	}
	s, _ := cur.(string)
	return s
}

func parseRenderGateSelection(allCharts bool, selectedCharts string) (map[string]bool, error) {
	if allCharts && strings.TrimSpace(selectedCharts) != "" {
		return nil, errors.New("use either --all or --charts, not both")
	}
	if allCharts {
		return nil, nil
	}
	if strings.TrimSpace(selectedCharts) == "" {
		return nil, errors.New("--render-gate requires --all or --charts")
	}

	selection := map[string]bool{}
	for _, chart := range strings.Split(selectedCharts, ",") {
		chart = strings.TrimSpace(chart)
		if chart == "" {
			continue
		}
		selection[chart] = true
	}
	if len(selection) == 0 {
		return nil, errors.New("--charts did not contain any chart names")
	}
	return selection, nil
}

func printRenderRows(rows []renderRow) {
	for _, row := range rows {
		fmt.Printf("%s: %s (%s) - %s\n", row.Chart, row.Status, row.Class, row.Detail)
	}
}

func renderRowsFailed(rows []renderRow) bool {
	for _, row := range rows {
		if row.Status != "ok" {
			return true
		}
	}
	return false
}

func isolatedHelmEnv(root string) ([]string, error) {
	repoCache := filepath.Join(root, "helm-repository-cache")
	if err := os.MkdirAll(repoCache, 0o755); err != nil {
		return nil, err
	}
	return append(os.Environ(),
		"HELM_REPOSITORY_CONFIG="+filepath.Join(root, "repositories.yaml"),
		"HELM_REPOSITORY_CACHE="+repoCache,
	), nil
}

func addDependencyRepositories(chartDir, workDir string, env []string) (string, error) {
	data, err := os.ReadFile(filepath.Join(chartDir, "Chart.yaml"))
	if err != nil {
		return "", err
	}

	var chart chartYAML
	if err := yaml.Unmarshal(data, &chart); err != nil {
		return "", err
	}

	seen := map[string]bool{}
	for _, dependency := range chart.Dependencies {
		repository := strings.TrimSpace(dependency.Repository)
		if repository == "" || strings.HasPrefix(repository, "file://") || strings.HasPrefix(repository, "oci://") || seen[repository] {
			continue
		}
		if !strings.HasPrefix(repository, "http://") && !strings.HasPrefix(repository, "https://") {
			continue
		}

		seen[repository] = true
		name := fmt.Sprintf("chart-dep-%d", len(seen))
		if out, err := runHelmWithEnv(workDir, env, "repo", "add", name, repository); err != nil {
			return out, err
		}
	}

	return "", nil
}

// retryHelm runs a helm network operation (repo add/update, dependency build) up
// to 3 times with a short linear backoff. These operations pull external subcharts
// from remote (Bitnami/OCI) repositories whose availability is flaky in CI; a
// transient fetch failure would otherwise fail the whole `--all` render gate and
// red an unrelated chart's PR. A genuinely missing/unresolvable dependency still
// fails all attempts and is reported exactly as before — the retry smooths
// transient errors, it does not mask deterministic breakage.
func retryHelm(fn func() (string, error)) (string, error) {
	const attempts = 5
	var (
		out string
		err error
	)
	for i := 1; i <= attempts; i++ {
		if out, err = fn(); err == nil {
			return out, nil
		}
		if i < attempts {
			// Linear backoff (3s, 6s, 9s, 12s -> ~30s total) to ride out a
			// rate-limited or briefly-unavailable upstream chart repository.
			time.Sleep(time.Duration(i) * 3 * time.Second)
		}
	}
	return out, err
}

// runHelmTemplate runs `helm template` and returns stderr followed by stdout,
// which failure details read, and stdout alone, the manifest stream the render
// assertions read, without the warnings helm logs to stderr (Helm 4 logs
// `level=WARN msg="this chart is deprecated"` there).
func runHelmTemplate(workDir string, env []string, args ...string) (string, string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()

	cmd := exec.CommandContext(ctx, "helm", args...)
	cmd.Dir = workDir
	if env != nil {
		cmd.Env = env
	}
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	err := cmd.Run()
	// Warnings first, as helm prints them before the manifest it renders.
	combined := stderr.String() + stdout.String()
	if ctx.Err() == context.DeadlineExceeded {
		return combined + "\nhelm command timed out", stdout.String(), ctx.Err()
	}
	return combined, stdout.String(), err
}

func runHelmWithEnv(workDir string, env []string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
	defer cancel()

	cmd := exec.CommandContext(ctx, "helm", args...)
	cmd.Dir = workDir
	if env != nil {
		cmd.Env = env
	}
	out, err := cmd.CombinedOutput()
	if ctx.Err() == context.DeadlineExceeded {
		return string(out) + "\nhelm command timed out", ctx.Err()
	}
	return string(out), err
}

func classifyTemplateFailure(output string) string {
	lower := strings.ToLower(output)
	if strings.Contains(lower, "required") || strings.Contains(lower, "is required") {
		return "required-value"
	}
	return "template-error"
}

// materializeLocalDependencies copies each `file://<relpath>` dependency source
// into the temp workspace at the same relative path the chart references, so an
// isolated `helm dependency build` resolves local library charts (a
// file://../<library> sibling) exactly as it would in the repository tree. Missing sources are
// left to `helm dependency build` to report as a normal missing-dependency.
func materializeLocalDependencies(root, chartDir, tmpRoot, tmpChart string, deps []chartDependency) error {
	for _, dependency := range deps {
		repository := strings.TrimSpace(dependency.Repository)
		if !strings.HasPrefix(repository, "file://") {
			continue
		}
		relPath := strings.TrimPrefix(repository, "file://")
		// Reject absolute paths (e.g. file:///tmp/lib → "/tmp/lib"): Helm resolves
		// them verbatim at render time, escaping the repo, whereas filepath.Join
		// below would fold the leading slash and pass the containment check — a
		// mismatch that would let an absolute dependency read outside root.
		if filepath.IsAbs(relPath) {
			return fmt.Errorf("local dependency %q uses an absolute path, which is not supported", repository)
		}
		srcDir := filepath.Clean(filepath.Join(chartDir, relPath))
		// Containment: a crafted `file://../../..` path in Chart.yaml must not let
		// the copy read outside the repository tree or write outside the isolated
		// render workspace. Legitimate local libraries (e.g. file://../<library>)
		// still resolve to a sibling under root/tmpRoot and pass the check.
		if !withinDir(root, srcDir) {
			return fmt.Errorf("local dependency %q resolves outside the repository root (%s)", repository, srcDir)
		}
		if !dirExists(srcDir) {
			continue
		}
		destDir := filepath.Clean(filepath.Join(tmpChart, relPath))
		if !withinDir(tmpRoot, destDir) {
			return fmt.Errorf("local dependency %q resolves outside the render workspace (%s)", repository, destDir)
		}
		if err := copyDir(srcDir, destDir); err != nil {
			return err
		}
	}
	return nil
}

// withinDir reports whether target is base itself or nested under it (after path
// cleaning), used to contain `file://` dependency paths so a crafted Chart.yaml
// cannot escape the repo/workspace via `..` traversal.
func withinDir(base, target string) bool {
	rel, err := filepath.Rel(base, target)
	if err != nil {
		return false
	}
	return rel == "." || (rel != ".." && !strings.HasPrefix(rel, ".."+string(os.PathSeparator)))
}

func copyDir(src, dst string) error {
	return filepath.WalkDir(src, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.Type()&os.ModeSymlink != 0 {
			return fmt.Errorf("symlink entries are not allowed in chart sources: %s", path)
		}

		relPath, err := filepath.Rel(src, path)
		if err != nil {
			return err
		}
		target := filepath.Join(dst, relPath)

		if d.IsDir() {
			return os.MkdirAll(target, 0o755)
		}

		info, err := d.Info()
		if err != nil {
			return err
		}
		return copyFile(path, target, info.Mode())
	})
}

func copyFile(src, dst string, mode os.FileMode) error {
	if info, err := os.Lstat(src); err != nil {
		return err
	} else if info.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("refusing to copy symlink target: %s", src)
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}

	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()

	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, mode)
	if err != nil {
		return err
	}
	defer out.Close()

	_, err = io.Copy(out, in)
	return err
}

func oneLine(value string) string {
	fields := strings.Fields(value)
	if len(fields) == 0 {
		return "no output"
	}
	text := strings.Join(fields, " ")
	if len(text) > 220 {
		return text[:220] + "..."
	}
	return text
}

func rel(root, path string) string {
	relPath, err := filepath.Rel(root, path)
	if err != nil {
		return filepath.ToSlash(path)
	}
	return filepath.ToSlash(relPath)
}

func fileExists(path string) bool {
	info, err := os.Stat(path)
	return err == nil && !info.IsDir()
}

func dirExists(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}

func fatal(err error) {
	fmt.Fprintln(os.Stderr, "error:", err)
	os.Exit(1)
}
