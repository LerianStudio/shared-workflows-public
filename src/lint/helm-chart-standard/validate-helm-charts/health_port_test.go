package main

import (
	"fmt"
	"strings"
	"testing"
)

// The health port (8099: /readyz, /metrics, probes) is internal only: the one
// way to reach it is a ClusterIP Service port named health, and no Ingress path
// may route to a readyz or metrics segment.
func TestHealthPortExposureMessage(t *testing.T) {
	const svc = `---
apiVersion: v1
kind: Service
metadata:
  name: app
spec:
%s
  ports:
    - name: %s
      port: %s
      targetPort: %s
`
	const ing = `---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: app
spec:
  rules:
    - http:
        paths:
          - path: %s
            pathType: Prefix
            backend:
              service:
                name: app
                port:
                  %s
`
	service := func(typ, name, port, target string) string {
		if typ != "" {
			typ = "  type: " + typ
		}
		return fmt.Sprintf(svc, typ, name, port, target)
	}
	ingress := func(path, backend string) string { return fmt.Sprintf(ing, path, backend) }

	type healthCase struct {
		name     string
		rendered string
		wantHit  bool
		want     string
	}
	cases := []healthCase{
		{"ClusterIP health port", service("ClusterIP", "health", "8099", "8099"), false, ""},
		{"untyped Service health port", service("", "health", "8099", "health"), false, ""},
		{"Ingress to the http port", ingress("/", "name: http"), false, ""},
		{"near-miss path", ingress("/readyzz", "number: 80"), false, ""},
		{"NodePort health port", service("NodePort", "health", "8099", "8099"), true, "Service/app (NodePort)"},
		{"LoadBalancer health port", service("LoadBalancer", "health", "8099", "8099"), true, "Service/app (LoadBalancer)"},
		{"http port targeting 8099", service("ClusterIP", "http", "80", "8099"), true, "Service/app"},
		{"http port targeting health", service("ClusterIP", "http", "80", "health"), true, "Service/app"},
		{"Ingress backend number 8099", ingress("/", "number: 8099"), true, "Ingress/app backend app:8099"},
		{"Ingress backend named health", ingress("/", "name: health"), true, "Ingress/app backend app:health"},
		{"Ingress /readyz", ingress("/readyz", "number: 80"), true, "Ingress/app path /readyz"},
		{"Ingress tenant readyz", ingress("/spi/readyz/tenant/x", "number: 80"), true, "Ingress/app path /spi/readyz/tenant/x"},
		{"Ingress /metrics", ingress("/metrics", "number: 80"), true, "Ingress/app path /metrics"},
	}
	// spec.defaultBackend routes every unmatched request, so a health port
	// behind it is as exposed as one behind a rule.
	const defaultBackend = `---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: app
spec:
  defaultBackend:
    service:
      name: app
      port:
        %s
`
	// http and health on one Service, http listed first (the good-service
	// layout), and the reverse order with a remapped health port listed second.
	const httpAndHealth = `---
apiVersion: v1
kind: Service
metadata:
  name: app
spec:
  ports:
    - name: http
      port: 80
      targetPort: 8080
    - name: health
      port: 8099
      targetPort: 8099
`
	// An Ingress backend that names a Service port by number reaches whatever
	// that port is: here port 80 is the ClusterIP health port, which passes on
	// its own, and the Ingress puts it on the edge.
	const healthSecond = `---
apiVersion: v1
kind: Service
metadata:
  name: app
spec:
  ports:
    - name: http
      port: 80
      targetPort: 8080
    - name: health
      port: 81
      targetPort: 8099
`
	// spec.defaultBackend and spec.rules together: each is checked, so a health
	// backend on either side is reported whatever the other one holds.
	const both = `---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: app
spec:
  defaultBackend:
    service:
      name: app
      port:
        %s
  rules:
    - http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: app
                port:
                  %s
`
	remapped := service("ClusterIP", "health", "80", "8099") + ingress("/", "number: 80")
	cases = append(cases,
		healthCase{"defaultBackend to the http port", fmt.Sprintf(defaultBackend, "name: http"), false, ""},
		healthCase{"defaultBackend named health", fmt.Sprintf(defaultBackend, "name: health"), true, "Ingress/app defaultBackend app:health"},
		healthCase{"defaultBackend number 8099", fmt.Sprintf(defaultBackend, "number: 8099"), true, "Ingress/app defaultBackend app:8099"},
		healthCase{"Ingress to a Service port named health", remapped, true, "Ingress/app backend app:80 (Service port health:80 targets 8099)"},
		// Each resolution path through the Service, so dropping the lookup in
		// checkBackend fails a case: defaultBackend by number, a named selector,
		// a port that is only named health, and one that only targets health.
		healthCase{"defaultBackend to a Service port named health", service("ClusterIP", "health", "80", "8080") + fmt.Sprintf(defaultBackend, "number: 80"), true, "Ingress/app defaultBackend app:80 (Service port health:80 targets 8080)"},
		healthCase{"rule by name to a port targeting health", service("ClusterIP", "web", "80", "health") + ingress("/", "name: web"), true, "Ingress/app backend app:web (Service port web:80 targets health)"},
		healthCase{"rule by number to a port only named health", service("ClusterIP", "health", "80", "8080") + ingress("/", "number: 80"), true, "Ingress/app backend app:80 (Service port health:80 targets 8080)"},
		healthCase{"rule by name to a port targeting 8099", service("ClusterIP", "web", "80", "8099") + ingress("/", "name: web"), true, "Ingress/app backend app:web (Service port web:80 targets 8099)"},
		healthCase{"defaultBackend to the http Service port", service("ClusterIP", "http", "80", "8080") + fmt.Sprintf(defaultBackend, "number: 80"), false, ""},
		// The good-service layout: http and health ports on one Service. A
		// backend on http must pass, so the port selector is what decides.
		healthCase{"defaultBackend to http beside a health port", httpAndHealth + fmt.Sprintf(defaultBackend, "name: http"), false, ""},
		healthCase{"rule by number to http beside a health port", httpAndHealth + ingress("/", "number: 80"), false, ""},
		healthCase{"rule by number to a health port listed second", healthSecond + ingress("/", "number: 81"), true, "Ingress/app backend app:81 (Service port health:81 targets 8099)"},
		healthCase{"defaultBackend clean, rule to health", healthSecond + fmt.Sprintf(both, "number: 80", "number: 81"), true, "Ingress/app backend app:81"},
		healthCase{"rule clean, defaultBackend to health", healthSecond + fmt.Sprintf(both, "number: 81", "number: 80"), true, "Ingress/app defaultBackend app:81"},
		healthCase{"defaultBackend and rule both clean", healthSecond + fmt.Sprintf(both, "number: 80", "name: http"), false, ""},
		healthCase{"Ingress to another Service's port 80", service("ClusterIP", "health", "80", "8099") + strings.Replace(ingress("/", "number: 80"), "name: app\n                port", "name: web\n                port", 1), false, ""},
	)
	for _, c := range cases {
		got := healthPortExposureMessage(c.rendered)
		if (got != "") != c.wantHit {
			t.Errorf("%s: healthPortExposureMessage = %q, want hit=%v", c.name, got, c.wantHit)
		}
		if c.wantHit && !strings.Contains(got, c.want) {
			t.Errorf("%s: message must contain %q, got %q", c.name, c.want, got)
		}
	}
}
