{{- define "hr-certflow.otel.validate" -}}
{{- if not .Values.otel.enabled -}}
{{- if .Values.otel.otlpEndpoint -}}
{{- fail "otel values require otel.enabled" -}}
{{- end -}}
{{- else -}}
{{- if not .Values.otel.otlpEndpoint -}}
{{- fail "otel.enabled requires otel.otlpEndpoint" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- /* Expects a dict with "root" (the chart root context) and "serviceName". */ -}}
{{- define "hr-certflow.otel.env" -}}
{{- $root := .root -}}
{{- if $root.Values.otel.enabled }}
- name: OTEL_ENABLED
  value: "true"
- name: OTEL_EXPORTER_OTLP_ENDPOINT
  value: {{ $root.Values.otel.otlpEndpoint | quote }}
- name: OTEL_SERVICE_NAME
  value: {{ .serviceName | quote }}
{{- if $root.Values.otel.deploymentEnvironment }}
- name: OTEL_DEPLOYMENT_ENVIRONMENT
  value: {{ $root.Values.otel.deploymentEnvironment | quote }}
{{- end }}
{{- end }}
{{- end -}}
