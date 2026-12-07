package main

import (
	"fmt"
	"regexp"
	"sort"
	"strings"

	"gopkg.in/yaml.v3"
)

var healthPathRe = regexp.MustCompile(`(^|/)(readyz|metrics)(/|$)`)

// healthPortExposureMessage lists rendered resources that expose the internal
// health port (8099: /readyz, /metrics). The only way to reach it is a ClusterIP
// Service port named health; no Ingress backend may target it, through
// spec.rules or spec.defaultBackend, and no Ingress path may carry a readyz or
// metrics segment. An Ingress backend is resolved through the Service the same
// release renders: a backend on port 80 of a Service whose port 80 is named
// health, or targets 8099, reaches the health port as surely as one on 8099.
func healthPortExposureMessage(rendered string) string {
	type backendPort struct {
		Name   string `yaml:"name"`
		Number int    `yaml:"number"`
	}
	type backend struct {
		Service struct {
			Name string      `yaml:"name"`
			Port backendPort `yaml:"port"`
		} `yaml:"service"`
	}
	type servicePort struct {
		Name       string `yaml:"name"`
		Port       int    `yaml:"port"`
		TargetPort string `yaml:"targetPort"`
	}
	type resource struct {
		Kind     string `yaml:"kind"`
		Metadata struct {
			Name string `yaml:"name"`
		} `yaml:"metadata"`
		Spec struct {
			Type           string        `yaml:"type"`
			Ports          []servicePort `yaml:"ports"`
			DefaultBackend *backend      `yaml:"defaultBackend"`
			Rules          []struct {
				HTTP struct {
					Paths []struct {
						Path    string  `yaml:"path"`
						Backend backend `yaml:"backend"`
					} `yaml:"paths"`
				} `yaml:"http"`
			} `yaml:"rules"`
		} `yaml:"spec"`
	}
	reachesHealth := func(p servicePort) bool {
		return p.Port == 8099 || p.TargetPort == "8099" || p.TargetPort == "health" || p.Name == "health"
	}

	var resources []resource
	services := map[string][]servicePort{}
	dec := yaml.NewDecoder(strings.NewReader(stripNonManifest(rendered)))
	for {
		var doc yaml.Node
		if err := dec.Decode(&doc); err != nil {
			break
		}
		var r resource
		if err := doc.Decode(&r); err != nil {
			continue
		}
		resources = append(resources, r)
		if r.Kind == "Service" {
			services[r.Metadata.Name] = append(services[r.Metadata.Name], r.Spec.Ports...)
		}
	}

	var hits []string
	checkBackend := func(id, where string, b backend) {
		svc := b.Service
		if svc.Name == "" && svc.Port.Name == "" && svc.Port.Number == 0 {
			return
		}
		port := cmpPort(svc.Port.Name, svc.Port.Number)
		if svc.Port.Number == 8099 || svc.Port.Name == "health" {
			hits = append(hits, fmt.Sprintf("%s %s %s:%s", id, where, svc.Name, port))
			return
		}
		for _, p := range services[svc.Name] {
			matches := (svc.Port.Name != "" && p.Name == svc.Port.Name) || (svc.Port.Number != 0 && p.Port == svc.Port.Number)
			if matches && reachesHealth(p) {
				hits = append(hits, fmt.Sprintf("%s %s %s:%s (Service port %s:%d targets %s)", id, where, svc.Name, port, p.Name, p.Port, p.TargetPort))
				return
			}
		}
	}

	for _, r := range resources {
		id := r.Kind + "/" + r.Metadata.Name
		if r.Kind == "Service" {
			for _, p := range r.Spec.Ports {
				if reachesHealth(p) && !((r.Spec.Type == "" || r.Spec.Type == "ClusterIP") && p.Name == "health") {
					hits = append(hits, fmt.Sprintf("%s (%s) port %s:%d", id, r.Spec.Type, p.Name, p.Port))
				}
			}
		}
		if r.Kind != "Ingress" {
			continue
		}
		if r.Spec.DefaultBackend != nil {
			checkBackend(id, "defaultBackend", *r.Spec.DefaultBackend)
		}
		for _, rule := range r.Spec.Rules {
			for _, p := range rule.HTTP.Paths {
				checkBackend(id, "backend", p.Backend)
				if healthPathRe.MatchString(p.Path) {
					hits = append(hits, fmt.Sprintf("%s path %s", id, p.Path))
				}
			}
		}
	}
	if len(hits) == 0 {
		return ""
	}
	sort.Strings(hits)
	return "health port exposed outside a ClusterIP Service port named health: " + strings.Join(hits, ", ")
}

func cmpPort(name string, number int) string {
	if name != "" {
		return name
	}
	return fmt.Sprint(number)
}
