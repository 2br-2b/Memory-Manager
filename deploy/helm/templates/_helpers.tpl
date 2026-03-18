{{/*
Expand the name of the chart.
*/}}
{{- define "persistag.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "persistag.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Chart label.
*/}}
{{- define "persistag.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels applied to every resource.
*/}}
{{- define "persistag.labels" -}}
helm.sh/chart: {{ include "persistag.chart" . }}
{{ include "persistag.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels.
*/}}
{{- define "persistag.selectorLabels" -}}
app.kubernetes.io/name: {{ include "persistag.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
ServiceAccount name.
*/}}
{{- define "persistag.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "persistag.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Qdrant URL — sub-chart service name or external override.
*/}}
{{- define "persistag.qdrantUrl" -}}
{{- if .Values.qdrant.enabled }}
{{- printf "http://%s-qdrant:6333" (include "persistag.fullname" .) }}
{{- else }}
{{- .Values.externalQdrant.url }}
{{- end }}
{{- end }}

{{/*
Name of the Secret that holds sensitive env vars.
*/}}
{{- define "persistag.secretName" -}}
{{- if .Values.existingSecret }}
{{- .Values.existingSecret }}
{{- else }}
{{- printf "%s-secret" (include "persistag.fullname" .) }}
{{- end }}
{{- end }}

{{/*
Bundled Postgres service name (used when postgres.enabled=true).
*/}}
{{- define "persistag.postgresName" -}}
{{- printf "%s-postgres" (include "persistag.fullname" .) }}
{{- end }}

{{/*
Validate required secrets are not left as placeholders.
Call this once from any top-level template (e.g. deployment.yaml).
*/}}
{{- define "persistag.validate" -}}
{{- $authMode := .Values.config.auth.mode | default "none" }}
{{- if not .Values.existingSecret }}
  {{- if ne $authMode "none" }}
    {{- if eq (.Values.secrets.apiKeys | default "") "CHANGEME" }}
      {{- fail "secrets.apiKeys must be set to a real value when auth is enabled. Generate a key with: openssl rand -hex 32 | xargs printf 'pt-%s\\n'" }}
    {{- end }}
  {{- end }}
{{- end }}
{{- if ne $authMode "none" }}
  {{- $_ := (printf "WARNING: PersisTag auth is enabled (mode=%s). Ensure secrets.apiKeys is set to a strong key and network access is properly restricted." $authMode) }}
{{- end }}
{{- end }}
