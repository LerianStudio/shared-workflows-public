package main

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"testing"
)

// The CLI tests run the validator as a built binary against the fixture
// repositories under testdata/, so they exercise the flags, the exit codes and
// the config loading exactly as the composite action does.
//
//   - testdata/clean is a repository that passes every rule once its config
//     (testdata/clean/config.yml) is applied, and that needs every list in it.
//   - testdata/dirty is a repository whose one chart breaks the static rules.
var validatorBin string

func TestMain(m *testing.M) {
	dir, err := os.MkdirTemp("", "helm-chart-standard-test-*")
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	validatorBin = filepath.Join(dir, "validator")
	build := exec.Command("go", "build", "-o", validatorBin, ".")
	if out, err := build.CombinedOutput(); err != nil {
		fmt.Fprintf(os.Stderr, "building the validator: %v\n%s", err, out)
		_ = os.RemoveAll(dir)
		os.Exit(1)
	}
	code := m.Run()
	if err := os.RemoveAll(dir); err != nil {
		fmt.Fprintf(os.Stderr, "the test binary is still at %s: %v\n", dir, err)
	}
	os.Exit(code)
}

type runResult struct {
	stdout, stderr string
	code           int
}

func runValidator(t *testing.T, args ...string) runResult {
	t.Helper()
	cmd := exec.Command(validatorBin, args...)
	// A namespace other than "default" on purpose: the validator pins its renders
	// to "default", so a developer's HELM_NAMESPACE or kube context must not change
	// any verdict below.
	cmd.Env = append(os.Environ(), "HELM_NAMESPACE=not-default", "KUBECONFIG="+filepath.Join(t.TempDir(), "none"))
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	err := cmd.Run()
	code := 0
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		code = exitErr.ExitCode()
	} else if err != nil {
		t.Fatalf("running the validator: %v", err)
	}
	return runResult{stdout.String(), stderr.String(), code}
}

func fixture(parts ...string) string {
	return filepath.Join(append([]string{"testdata"}, parts...)...)
}

// violationKeys returns "<chart> <rule> <path>" for every violation line printed
// under the first section of stdout.
func violationKeys(stdout string) []string {
	var keys []string
	for _, line := range strings.Split(stdout, "\n") {
		if !strings.HasPrefix(line, "- ") {
			continue
		}
		head, _, ok := strings.Cut(strings.TrimPrefix(line, "- "), ": ")
		if !ok {
			continue
		}
		fields := strings.Fields(head)
		if len(fields) == 3 {
			keys = append(keys, strings.Join(fields, " "))
		}
	}
	sort.Strings(keys)
	return keys
}

func TestStrictPassesACompliantRepositoryWithItsConfig(t *testing.T) {
	r := runValidator(t, "--root", fixture("clean"), "--strict", "--config", fixture("clean", "config.yml"))
	if r.code != 0 {
		t.Fatalf("exit %d, want 0\n%s%s", r.code, r.stdout, r.stderr)
	}
	if want := "helm chart standard strict: 0 current violation(s), 0 baseline entries\n"; r.stdout != want {
		t.Errorf("stdout %q, want %q", r.stdout, want)
	}
}

// Without its config the same repository fails, on exactly the entries the
// config waives: nothing about those charts is exempt in code.
func TestStrictWithoutConfigFlagsEveryWaivedEntry(t *testing.T) {
	for _, args := range [][]string{
		{"--root", fixture("clean"), "--strict"},
		{"--root", fixture("clean"), "--strict", "--config", fixture("clean", "absent.yml")},
	} {
		r := runValidator(t, args...)
		if r.code != 1 {
			t.Fatalf("%v: exit %d, want 1\n%s", args, r.code, r.stdout)
		}
		want := []string{
			"waived-service default-credential charts/waived-service/values.yaml:secrets.LEGACY_PASS",
			"waived-service secret-in-configmap charts/waived-service/templates/configmap.yaml:SECRETS_BACKEND",
		}
		if got := violationKeys(r.stdout); strings.Join(got, "\n") != strings.Join(want, "\n") {
			t.Errorf("%v: violations\n%s\nwant\n%s", args, strings.Join(got, "\n"), strings.Join(want, "\n"))
		}
	}
	r := runValidator(t, "--root", fixture("clean"), "--strict", "--config", fixture("clean", "absent.yml"))
	if !strings.Contains(r.stderr, "no chart exceptions applied") {
		t.Errorf("a missing config file must be reported on stderr, got %q", r.stderr)
	}
}

func TestStrictFlagsEveryStaticRule(t *testing.T) {
	r := runValidator(t, "--root", fixture("dirty"), "--strict")
	if r.code != 1 {
		t.Fatalf("exit %d, want 1\n%s", r.code, r.stdout)
	}
	const c = "bad-service "
	want := []string{
		c + "default-credential charts/bad-service/values.yaml:auth.password",
		c + "default-credential charts/bad-service/values.yaml:auth.password",
		c + "default-credential charts/bad-service/values.yaml:configmap.DATABASE_URL",
		c + "default-credential charts/bad-service/values.yaml:configmap.DB_PASSWORD",
		c + "dependency-lock charts/bad-service/Chart.lock",
		c + "dual-secret-infra-password charts/bad-service/templates/secret.yaml:POSTGRES_PASSWORD",
		c + "invalid-chart-type charts/bad-service/Chart.yaml",
		c + "missing-helpers charts/bad-service/templates/_helpers.tpl",
		c + "missing-values-template charts/bad-service/values-template.yaml",
		c + "nonstandard-helper-name charts/bad-service/templates/helpers.tpl",
		c + "nonstandard-secret-template-name charts/bad-service/templates/secret.yaml",
		c + "privilege-escalation charts/bad-service/values.yaml:securityContext.allowPrivilegeEscalation",
		c + "readme-contract charts/bad-service/README.md",
		c + "readme-contract charts/bad-service/README.md",
		c + "readme-contract charts/bad-service/README.md",
		c + "readme-contract charts/bad-service/README.md",
		c + "readme-contract charts/bad-service/README.md",
		c + "readme-contract charts/bad-service/README.md",
		c + "root-user charts/bad-service/values.yaml:securityContext.runAsUser",
		c + "run-as-root charts/bad-service/values.yaml:securityContext.runAsNonRoot",
		c + "secret-in-configmap charts/bad-service/templates/configmap.yaml:SIGNING_KEY_SECRET",
		c + "secret-in-configmap charts/bad-service/values.yaml:configmap.DATABASE_URL",
		c + "secret-in-configmap charts/bad-service/values.yaml:configmap.DB_PASSWORD",
		c + "template-default-secret charts/bad-service/templates/secret.yaml:CLIENT_SECRET",
		c + "writable-root-filesystem charts/bad-service/values.yaml:securityContext.readOnlyRootFilesystem",
	}
	if got := violationKeys(r.stdout); strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Errorf("violations\n%s\nwant\n%s", strings.Join(got, "\n"), strings.Join(want, "\n"))
	}
	// FEATURE_TOKEN defaults to "false": a toggle on a token-shaped key, not a credential.
	if strings.Contains(r.stdout, "FEATURE_TOKEN") {
		t.Errorf("a boolean default on a token-shaped key must not be flagged:\n%s", r.stdout)
	}
}

func TestInvalidConfigFailsTheRun(t *testing.T) {
	config := filepath.Join(t.TempDir(), "config.yml")
	if err := os.WriteFile(config, []byte("external_secret: [x]\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	r := runValidator(t, "--root", fixture("clean"), "--strict", "--config", config)
	if r.code != 1 || !strings.Contains(r.stderr, "external_secret") {
		t.Errorf("an unknown key must fail loudly, got exit %d stderr %q", r.code, r.stderr)
	}
	if r.stdout != "" {
		t.Errorf("no validation may run on an invalid config, got stdout %q", r.stdout)
	}
}

// Baseline mode accepts what the baseline records, fails on anything new, and
// fails on a stale entry unless told to allow it. Strict mode refuses a
// non-empty baseline outright.
func TestBaselineModes(t *testing.T) {
	baseline := filepath.Join(t.TempDir(), "baseline.yml")

	r := runValidator(t, "--root", fixture("dirty"), "--write-baseline", "--baseline", baseline)
	if r.code != 0 || !strings.Contains(r.stdout, "(25 violations)") {
		t.Fatalf("write-baseline: exit %d stdout %q", r.code, r.stdout)
	}

	r = runValidator(t, "--root", fixture("dirty"), "--baseline", baseline)
	if r.code != 0 || !strings.Contains(r.stdout, "25 current violation(s), 0 unbaselined, 0 stale") {
		t.Errorf("baseline covering every violation: exit %d stdout %q", r.code, r.stdout)
	}

	r = runValidator(t, "--root", fixture("dirty"), "--strict", "--baseline", baseline)
	if r.code != 1 || !strings.Contains(r.stdout, "25 baseline entries") {
		t.Errorf("strict with a non-empty baseline: exit %d stdout %q", r.code, r.stdout)
	}

	// The clean repository violates nothing, so the dirty baseline is all stale.
	args := []string{"--root", fixture("clean"), "--config", fixture("clean", "config.yml"), "--baseline", baseline}
	r = runValidator(t, args...)
	if r.code != 1 || !strings.Contains(r.stdout, "stale baseline entries:") {
		t.Errorf("stale baseline: exit %d stdout %q", r.code, r.stdout)
	}
	r = runValidator(t, append(args, "--allow-stale-baseline")...)
	if r.code != 0 {
		t.Errorf("stale baseline allowed: exit %d stdout %q", r.code, r.stdout)
	}

	// A violation the baseline does not record fails.
	r = runValidator(t, "--root", fixture("clean"), "--baseline", baseline, "--allow-stale-baseline")
	if r.code != 1 || !strings.Contains(r.stdout, "unbaselined violations:") {
		t.Errorf("unbaselined violation: exit %d stdout %q", r.code, r.stdout)
	}

	r = runValidator(t, "--root", fixture("clean"))
	if r.code != 1 || !strings.Contains(r.stderr, "--baseline is required") {
		t.Errorf("baseline mode without a baseline: exit %d stderr %q", r.code, r.stderr)
	}
}

func requireHelm(t *testing.T) {
	t.Helper()
	if _, err := exec.LookPath("helm"); err != nil {
		// In CI a missing helm means the render gate went untested while `go test`
		// still reports ok; on a developer machine it is just a missing tool.
		if os.Getenv("CI") != "" {
			t.Fatalf("helm is not on PATH, so the render gate tests did not run: %v", err)
		}
		t.Skip("helm not on PATH")
	}
}

func renderRows(stdout string) map[string]string {
	rows := map[string]string{}
	for _, line := range strings.Split(strings.TrimSpace(stdout), "\n") {
		if chart, rest, ok := strings.Cut(line, ": "); ok {
			rows[chart] = rest
		}
	}
	return rows
}

// The render gate builds every fixture offline: the library consumer resolves
// its file:// dependency, and the collapse chart bundles a local stub named
// like a Bitnami datastore, so the collapse render runs without a registry.
func TestRenderGate(t *testing.T) {
	requireHelm(t)
	values := fixture("clean", "render-values")

	r := runValidator(t, "--root", fixture("clean"), "--render-gate", "--all",
		"--sample-values-dir", values, "--config", fixture("clean", "config.yml"))
	if r.code != 0 {
		t.Fatalf("with config: exit %d\n%s%s", r.code, r.stdout, r.stderr)
	}
	rows := renderRows(r.stdout)
	for chart, want := range map[string]string{
		"good-service":   "ok (render-ok) - using default values; helm dependency build and helm template succeeded",
		"waived-service": "ok (render-ok)",
		"external-ref":   "ok (render-ok)",
		"fixture-lib":    "ok (skipped-library)",
		"lib-consumer":   "ok (render-ok) - using sample values render-values/lib-consumer.yaml;",
		"collapse-host":  "collapse renders passed for release name(s) postgresql",
	} {
		if !strings.Contains(rows[chart], want) {
			t.Errorf("with config: %s row %q, want it to contain %q", chart, rows[chart], want)
		}
	}

	r = runValidator(t, "--root", fixture("clean"), "--render-gate", "--all", "--sample-values-dir", values)
	if r.code != 1 {
		t.Fatalf("without config: exit %d, want 1\n%s", r.code, r.stdout)
	}
	rows = renderRows(r.stdout)
	for chart, want := range map[string]string{
		"external-ref":  "fail (dangling-secret-ref)",
		"collapse-host": "fail (dangling-host-ref)",
		"good-service":  "ok (render-ok)",
	} {
		if !strings.HasPrefix(rows[chart], want) {
			t.Errorf("without config: %s row %q, want prefix %q", chart, rows[chart], want)
		}
	}
	if !strings.Contains(rows["external-ref"], "operator-made-secret") ||
		!strings.Contains(rows["collapse-host"], "DB_HOST=postgresql-postgresql.") {
		t.Errorf("failures must name the reference:\n%s", r.stdout)
	}
}

// A render holding a document yaml.v3 cannot decode fails the gate, on the
// normal render and on a collapse render alike; a chart that renders nothing
// while helm logs a deprecation warning to stderr still passes.
func TestRenderGateFailsAnUndecodableManifest(t *testing.T) {
	requireHelm(t)
	r := runValidator(t, "--root", fixture("undecodable"), "--render-gate", "--all")
	if r.code != 1 {
		t.Fatalf("exit %d, want 1\n%s%s", r.code, r.stdout, r.stderr)
	}
	rows := renderRows(r.stdout)
	for chart, want := range map[string]string{
		"dup-label":        "fail (undecodable-manifest)",
		"dup-on-collapse":  "fail (undecodable-manifest)",
		"deprecated-empty": "ok (render-ok)",
	} {
		if !strings.HasPrefix(rows[chart], want) {
			t.Errorf("%s row %q, want prefix %q", chart, rows[chart], want)
		}
	}
	if !strings.Contains(rows["dup-label"], "in Deployment/dup-label") {
		t.Errorf("dup-label must name the object: %q", rows["dup-label"])
	}
	if !strings.Contains(rows["dup-on-collapse"], `collapse render (release "postgresql")`) {
		t.Errorf("dup-on-collapse must fail on the collapse render: %q", rows["dup-on-collapse"])
	}
}

func TestRenderGateSelection(t *testing.T) {
	requireHelm(t)

	r := runValidator(t, "--root", fixture("clean"), "--render-gate", "--charts", "good-service,fixture-lib")
	rows := renderRows(r.stdout)
	if r.code != 0 || len(rows) != 2 || rows["good-service"] == "" || rows["fixture-lib"] == "" {
		t.Errorf("--charts renders only the named charts: exit %d\n%s", r.code, r.stdout)
	}

	r = runValidator(t, "--root", fixture("clean"), "--render-gate", "--charts", "good-service,nope")
	if r.code != 1 || !strings.Contains(r.stderr, "unknown chart(s): nope") {
		t.Errorf("unknown chart: exit %d stderr %q", r.code, r.stderr)
	}

	r = runValidator(t, "--root", fixture("clean"), "--render-gate")
	if r.code != 1 || !strings.Contains(r.stderr, "--render-gate requires --all or --charts") {
		t.Errorf("no selection: exit %d stderr %q", r.code, r.stderr)
	}
}

// A chart that needs operator values and has no fixture says which fixture file
// is missing, under whatever directory the caller named.
func TestRenderGateNamesTheMissingFixture(t *testing.T) {
	requireHelm(t)
	empty := filepath.Join(fixture("clean"), "render-values-empty-"+fmt.Sprint(os.Getpid()))
	if err := os.Mkdir(empty, 0o755); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(empty) })

	r := runValidator(t, "--root", fixture("clean"), "--render-gate", "--charts", "lib-consumer", "--sample-values-dir", empty)
	row := renderRows(r.stdout)["lib-consumer"]
	want := "missing render fixture " + filepath.Base(empty) + "/lib-consumer.yaml;"
	if r.code != 1 || !strings.HasPrefix(row, "fail (required-value)") || !strings.Contains(row, want) {
		t.Errorf("exit %d row %q, want a required-value failure containing %q", r.code, row, want)
	}
}
