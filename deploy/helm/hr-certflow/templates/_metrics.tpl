{{- define "hr-certflow.metrics.validate" -}}
{{- if and .Values.metrics.service.enabled (not .Values.metrics.enabled) -}}
{{- fail "metrics.service.enabled requires metrics.enabled" -}}
{{- end -}}
{{- if and .Values.metrics.ingress.enabled (not .Values.metrics.enabled) -}}
{{- fail "metrics.ingress.enabled requires metrics.enabled" -}}
{{- end -}}
{{- if and .Values.metrics.ingress.enabled (not .Values.metrics.service.enabled) -}}
{{- fail "metrics.ingress.enabled requires metrics.service.enabled" -}}
{{- end -}}
{{- if and .Values.metrics.ingress.enabled (not .Values.metrics.ingress.host) -}}
{{- fail "metrics.ingress.enabled requires metrics.ingress.host" -}}
{{- end -}}
{{- if and .Values.metrics.ingress.enabled (not .Values.metrics.ingress.className) -}}
{{- fail "metrics.ingress.enabled requires metrics.ingress.className" -}}
{{- end -}}
{{- if not .Values.metrics.enabled -}}
{{- if or .Values.metrics.allowedCidrs .Values.metrics.trustedProxyCidrs .Values.metrics.service.enabled .Values.metrics.ingress.enabled .Values.metrics.ingress.host .Values.metrics.ingress.className -}}
{{- fail "metrics values require metrics.enabled" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "hr-certflow.metrics.serviceName" -}}
{{- printf "%s-metrics" (include "hr-certflow.fullname" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "hr-certflow.metrics.env" -}}
{{- if .Values.metrics.enabled }}
- name: METRICS_ENABLED
  value: "true"
- name: METRICS_ALLOWED_CIDRS
  value: {{ join "," (.Values.metrics.allowedCidrs | default (list)) | quote }}
- name: METRICS_TRUSTED_PROXY_CIDRS
  value: {{ join "," (.Values.metrics.trustedProxyCidrs | default (list)) | quote }}
{{- end }}
{{- end -}}
