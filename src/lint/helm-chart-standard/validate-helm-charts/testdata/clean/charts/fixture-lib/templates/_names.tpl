{{- define "fixture-lib.label" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
{{- end -}}
