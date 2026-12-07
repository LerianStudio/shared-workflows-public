package main

import (
	"fmt"
	"strings"
	"testing"
)

// A file:///tmp/lib dependency yields an absolute relPath ("/tmp/lib"). Helm
// resolves it verbatim at render time (outside the repo), so it must be rejected
// before the containment check — which filepath.Join would otherwise let pass by
// folding the leading slash into chartDir.
func TestMaterializeLocalDependencies_RejectsAbsolutePath(t *testing.T) {
	deps := []chartDependency{{Name: "lib", Repository: "file:///tmp/lib"}}
	err := materializeLocalDependencies("/repo", "/repo/charts/x", "/tmp/render", "/tmp/render/x", deps)
	if err == nil {
		t.Fatal("expected error for absolute file:// dependency, got nil")
	}
	if !strings.Contains(err.Error(), "absolute path") {
		t.Fatalf("expected absolute-path error, got: %v", err)
	}
}

// H1 has two halves. The Secret half was already asserted; this is the host
// half: under a collapse release name, an app helper that rebuilds
// "<release>-<subchart>" by hand writes a ConfigMap host that resolves in no
// namespace, and the install still reports success because the workload only
// fails when it first opens the connection.
func TestDanglingCollapseHostMessage(t *testing.T) {
	const rendered = `---
apiVersion: v1
kind: Service
metadata:
  name: mongodb
  namespace: data
---
apiVersion: v1
kind: Service
metadata:
  name: mongodb-headless
  namespace: data
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: app
  namespace: app
data:
  MONGO_HOST: "%s"
  PEER_BASE_PATH: "http://peer-api.peer.svc.cluster.local:3002/v1"
`
	cases := []struct {
		name, host, chart string
		wantHit           bool
	}{
		{"hand-rolled release prefix", "mongodb-mongodb.data.svc.cluster.local", "some-chart", true},
		{"collapse honored", "mongodb.data.svc.cluster.local", "some-chart", false},
		{"right name, wrong namespace", "mongodb.other.svc.cluster.local", "some-chart", true},
		{"statefulset pod under a rendered service", "mongodb-0.mongodb-headless.data.svc.cluster.local", "some-chart", false},
		{"statefulset pod under a missing service", "mongodb-0.mongodb-gone.data.svc.cluster.local", "some-chart", true},
		{"unrelated sibling release", "other-manager.other.svc.cluster.local", "some-chart", false},
		{"waived chart and key", "mongodb-mongodb.data.svc.cluster.local", "waived-chart", false},
	}
	withWaivers(t, config{DanglingHostWaivers: []string{"waived-chart:MONGO_HOST"}})
	for _, c := range cases {
		got := danglingCollapseHostMessage(fmt.Sprintf(rendered, c.host), "mongodb", c.chart)
		if (got != "") != c.wantHit {
			t.Errorf("%s: danglingCollapseHostMessage(%q) = %q, want hit=%v", c.name, c.host, got, c.wantHit)
		}
		if c.wantHit && !strings.Contains(got, "MONGO_HOST") {
			t.Errorf("%s: message must name the ConfigMap key, got %q", c.name, got)
		}
	}
}

// A chart writes a host into a ConfigMap or straight into a container env, and
// a chart can do both: its ConfigMap and its migration Job build the same
// hand-rolled "<release>-postgresql-primary". A scan that read only ConfigMap data would
// report the class closed the moment the ConfigMap half was fixed, while the
// Job still blocked forever on a host that resolves in no namespace.
func TestDanglingCollapseHostMessageReadsContainerEnv(t *testing.T) {
	const rendered = `---
apiVersion: v1
kind: Service
metadata:
  name: postgresql-primary
  namespace: data
---
apiVersion: batch/v1
kind: Job
metadata:
  name: migrations
  namespace: data
spec:
  template:
    spec:
      initContainers:
        - name: wait-for-db
          env:
            - name: POSTGRES_HOST
              value: "%s.data.svc.cluster.local"
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgresql
                  key: password
`
	bad := fmt.Sprintf(rendered, "postgresql-postgresql-primary")
	got := danglingCollapseHostMessage(bad, "postgresql", "some-chart")
	if !strings.Contains(got, "POSTGRES_HOST") {
		t.Errorf("a Job env host that misses the collapse must be named, got %q", got)
	}
	good := fmt.Sprintf(rendered, "postgresql-primary")
	if got := danglingCollapseHostMessage(good, "postgresql", "some-chart"); got != "" {
		t.Errorf("a Job env host that honours the collapse must pass, got %q", got)
	}
	// The waiver keys on the env name exactly as it keys on a ConfigMap key.
	withWaivers(t, config{DanglingHostWaivers: []string{"some-chart:POSTGRES_HOST"}})
	if got := danglingCollapseHostMessage(bad, "postgresql", "some-chart"); got != "" {
		t.Errorf("waived chart and env name must pass, got %q", got)
	}
}

// A rejected document used to end the walk, so renderedNames came back short
// with no signal at all. The one negative assertion built on it, "with
// useExistingSecret set the chart must not also create its own Secret", then
// passed on a release that did create one.
func TestDecodeManifestsReportsARejectedDocument(t *testing.T) {
	const good = "---\nkind: Secret\nmetadata:\n  name: first\n---\nkind: Secret\nmetadata:\n  name: last\n"
	if got := renderedNames(t, good, "Secret"); len(got) != 2 {
		t.Fatalf("every object in a readable stream must be returned, got %v", got)
	}
	// A leading tab is a YAML syntax error, so the decoder rejects the second
	// document and the third is never reached.
	const truncating = "---\nkind: Secret\nmetadata:\n  name: first\n---\n\tkind: Secret\n---\nkind: Secret\nmetadata:\n  name: last\n"
	if _, err := decodeManifests(truncating); err == nil {
		t.Fatal("a document the decoder rejects must be reported, not read as the end of the stream")
	}
	// A document that parses but is not an object reaches the walk instead of
	// the stream decoder. Dropping it silently is the same hole one layer in:
	// the list comes back short and the negative assertions built on it pass
	// while asserting nothing.
	for _, notAnObject := range []string{
		"---\nkind: Secret\nmetadata:\n  name: first\n---\n- a\n- b\n",
		"---\nkind: Secret\nmetadata:\n  name: first\n---\njust-a-scalar\n",
	} {
		if _, err := decodeManifests(notAnObject); err == nil {
			t.Errorf("a document that is not an object must be reported, not dropped: %q", notAnObject)
		}
	}
	// Helm accepts a duplicated mapping key (the last value wins) and yaml.v3
	// refuses it. A Deployment with a duplicated label used to drop out of every
	// render assertion while the chart reported render-ok.
	const duplicated = "---\nkind: Secret\nmetadata:\n  name: first\n---\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\n  labels:\n    app: a\n    app: b\n"
	_, err := decodeManifests(duplicated)
	if err == nil {
		t.Fatal("a document with a duplicated mapping key must be reported")
	}
	if !strings.Contains(err.Error(), "document 2 (Deployment/api) cannot be decoded as an object: ") {
		t.Errorf("the failure must name the object, then give the reason, got %q", err)
	}
	// A name set through an alias names the resolved value, not the anchor.
	const aliased = "---\nkind: Deployment\nx: &appName api\nmetadata:\n  name: *appName\n  labels:\n    app: a\n    app: b\n"
	if _, err := decodeManifests(aliased); err == nil || !strings.Contains(err.Error(), "(Deployment/api)") {
		t.Errorf("an aliased name must resolve, got %v", err)
	}
	// Several duplicates make a long reason; the object still leads the row.
	several := "---\nkind: Deployment\nmetadata:\n  name: api\n  labels:\n    app: a\n    app: b\n    tier: a\n    tier: b\n    team: a\n    team: b\n"
	if _, err := decodeManifests(several); err == nil || !strings.Contains(oneLine(err.Error()), "(Deployment/api)") {
		t.Errorf("the object must survive oneLine with several duplicates, got %q", oneLine(fmt.Sprint(err)))
	}
	// A long name is capped, so oneLine keeps the reason in the row.
	long := "---\nkind: ConfigMap\nmetadata:\n  name: " + strings.Repeat("a", 200) + "\ndata:\n  k: a\n  k: b\n"
	if _, err := decodeManifests(long); err == nil || !strings.Contains(oneLine(err.Error()), "already defined") {
		t.Errorf("the reason must survive oneLine with a long name, got %q", oneLine(fmt.Sprint(err)))
	}
	// An empty document and one holding only comments are what a manifest
	// stream is full of, and both decode without an error into a nil map, so
	// neither is affected by the rule above.
	const separators = "---\nkind: Secret\nmetadata:\n  name: first\n---\n---\n# nothing here\n---\nkind: Secret\nmetadata:\n  name: last\n"
	if got := renderedNames(t, separators, "Secret"); len(got) != 2 {
		t.Errorf("empty documents must be skipped, not reported, got %v", got)
	}
}

// renderedNames returns the metadata.name of every object of one kind in a
// rendered manifest stream.
func renderedNames(t *testing.T, rendered, kind string) []string {
	t.Helper()
	docs, err := decodeManifests(rendered)
	if err != nil {
		t.Fatalf("decoding the rendered manifest: %v", err)
	}
	var names []string
	for _, m := range docs {
		if k, _ := m["kind"].(string); k != kind {
			continue
		}
		if name := nestedString(m, "metadata", "name"); name != "" {
			names = append(names, name)
		}
	}
	return names
}

// A ServiceAccount is namespaced, so a Deployment pinned to one namespace with
// its ServiceAccount rendered into another installs cleanly, reports STATUS:
// deployed, and never creates a pod: every resource carries the chart's pinned
// namespace except the ServiceAccount, which takes the release namespace.
func TestServiceAccountNamespaceMessage(t *testing.T) {
	const rendered = `---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: %s
%s
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: app
  namespace: pinned
spec:
  template:
    spec:
      serviceAccountName: app
`
	cases := []struct {
		name, saName, saNamespace string
		wantHit                   bool
	}{
		{"account left on the release namespace", "app", "", true},
		{"account in another namespace", "app", "  namespace: elsewhere", true},
		{"account alongside its workload", "app", "  namespace: pinned", false},
		{"account this release does not render", "other", "  namespace: pinned", false},
	}
	for _, c := range cases {
		got := serviceAccountNamespaceMessage(fmt.Sprintf(rendered, c.saName, c.saNamespace), "release-ns")
		if (got != "") != c.wantHit {
			t.Errorf("%s: serviceAccountNamespaceMessage = %q, want hit=%v", c.name, got, c.wantHit)
		}
		if c.wantHit && !strings.Contains(got, `ServiceAccount "app"`) {
			t.Errorf("%s: message must name the account, got %q", c.name, got)
		}
	}

	// The false positive that made this take a release namespace: the ServiceAccount writes .Release.Namespace while the
	// workload writes nothing, so the two agree in every real install.
	const oneSideExplicit = `---
apiVersion: v1
kind: ServiceAccount
metadata:
  name: app
  namespace: release-ns
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: app
spec:
  template:
    spec:
      serviceAccountName: app
`
	if got := serviceAccountNamespaceMessage(oneSideExplicit, "release-ns"); got != "" {
		t.Errorf("an account pinned to the release namespace must pass, got %q", got)
	}
}

func TestWithinDir(t *testing.T) {
	cases := []struct {
		name         string
		base, target string
		want         bool
	}{
		{"base itself", "/repo", "/repo", true},
		{"nested", "/repo", "/repo/charts/lib", true},
		{"parent traversal", "/repo", "/repo/../etc", false},
		{"sibling absolute", "/repo", "/etc", false},
	}
	for _, c := range cases {
		if got := withinDir(c.base, c.target); got != c.want {
			t.Errorf("%s: withinDir(%q,%q)=%v want %v", c.name, c.base, c.target, got, c.want)
		}
	}
}

// An operator-provisioned Secret listed in external_secrets may be referenced
// without being rendered; any other non-rendered reference still fails.
func TestDanglingSecretRefMessageHonoursExternalSecrets(t *testing.T) {
	const rendered = `---
apiVersion: v1
kind: Secret
metadata:
  name: app
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: app
spec:
  template:
    spec:
      containers:
        - name: app
          envFrom:
            - secretRef:
                name: app
          env:
            - name: VENDOR_KEY
              valueFrom:
                secretKeyRef:
                  name: operator-made
                  key: VENDOR_KEY
      volumes:
        - name: certs
          secret:
            secretName: tls-made-elsewhere
`
	got := danglingSecretRefMessage(rendered)
	if !strings.Contains(got, "operator-made") || !strings.Contains(got, "tls-made-elsewhere") {
		t.Fatalf("both non-rendered Secrets must be named without a waiver, got %q", got)
	}
	withWaivers(t, config{ExternalSecrets: []string{"operator-made"}})
	got = danglingSecretRefMessage(rendered)
	if strings.Contains(got, "operator-made") || !strings.Contains(got, "tls-made-elsewhere") {
		t.Errorf("only the listed Secret may pass, got %q", got)
	}
	withWaivers(t, config{ExternalSecrets: []string{"operator-made", "tls-made-elsewhere"}})
	if got := danglingSecretRefMessage(rendered); got != "" {
		t.Errorf("every reference rendered or listed must pass, got %q", got)
	}
}

func TestParseRenderGateSelection(t *testing.T) {
	if sel, err := parseRenderGateSelection(true, ""); err != nil || sel != nil {
		t.Errorf("--all: got %v, %v", sel, err)
	}
	if sel, err := parseRenderGateSelection(false, " a, ,b "); err != nil || len(sel) != 2 || !sel["a"] || !sel["b"] {
		t.Errorf("--charts: got %v, %v", sel, err)
	}
	for _, c := range []struct {
		all    bool
		charts string
	}{{true, "a"}, {false, ""}, {false, " , "}} {
		if _, err := parseRenderGateSelection(c.all, c.charts); err == nil {
			t.Errorf("all=%v charts=%q: want an error", c.all, c.charts)
		}
	}
}
