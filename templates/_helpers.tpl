{{- define "armhub.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{- define "armhub.fullname" -}}
{{- default (printf "%s-%s" .Release.Name (include "armhub.name" .)) .Values.fullnameOverride | trunc 40 | trimSuffix "-" -}}
{{- end -}}

{{- define "armhub.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | quote }}
app.kubernetes.io/name: {{ include "armhub.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "armhub.selectorLabels" -}}
app.kubernetes.io/name: {{ include "armhub.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "armhub.authSecret" -}}
{{- default (printf "%s-auth" (include "armhub.fullname" .)) .Values.auth.existingSecret -}}
{{- end -}}

{{- define "armhub.postgresSecret" -}}
{{- default (printf "%s-postgresql" (include "armhub.fullname" .)) .Values.postgresql.auth.existingSecret -}}
{{- end -}}

{{- define "armhub.redisSecret" -}}
{{- default (printf "%s-redis" (include "armhub.fullname" .)) .Values.redis.auth.existingSecret -}}
{{- end -}}

# Explicit values win; reuse generated credentials on upgrades to preserve access.
{{- define "armhub.secretValue" -}}
{{- $value := .value -}}
{{- if not $value -}}
  {{- $secret := lookup "v1" "Secret" .root.Release.Namespace .name -}}
  {{- if and $secret $secret.data (hasKey $secret.data .key) -}}
    {{- $value = index $secret.data .key | b64dec -}}
  {{- else -}}
    {{- $value = randAlphaNum 48 -}}
  {{- end -}}
{{- end -}}
{{- $value | b64enc -}}
{{- end -}}

{{- define "armhub.postgresHost" -}}
{{- if .Values.postgresql.enabled -}}
{{- printf "%s-postgresql" (include "armhub.fullname" .) -}}
{{- else -}}
{{- required "postgresql.external.host is required when postgresql.enabled=false" .Values.postgresql.external.host -}}
{{- end -}}
{{- end -}}

{{- define "armhub.validate" -}}
{{- if ne (int .Values.replicaCount) 1 -}}
{{- fail "replicaCount must be 1: node WebSocket sessions and runbooks are stored in panel memory" -}}
{{- end -}}
{{- $_ := required "image.tag must be set to a published release tag or commit hash" .Values.image.tag -}}
{{- if .Values.postgresql.enabled -}}
  {{- if .Values.postgresql.external.host -}}{{- fail "Choose bundled PostgreSQL or postgresql.external.host, not both" -}}{{- end -}}
  {{- if ne .Values.postgresql.tls.sslMode "disable" -}}{{- fail "Bundled PostgreSQL does not configure server TLS; use sslMode=disable or an external TLS-enabled server" -}}{{- end -}}
{{- else -}}
  {{- $_ := required "postgresql.external.host is required" .Values.postgresql.external.host -}}
  {{- if not (or .Values.postgresql.auth.existingSecret .Values.postgresql.auth.password) -}}{{- fail "External PostgreSQL requires postgresql.auth.existingSecret or postgresql.auth.password" -}}{{- end -}}
{{- end -}}
{{- if and (not .Values.victoriametrics.enabled) (not .Values.victoriametrics.external.url) -}}
{{- fail "victoriametrics.external.url is required when victoriametrics.enabled=false" -}}
{{- end -}}
{{- if and .Values.victoriametrics.enabled .Values.victoriametrics.external.url -}}{{- fail "Choose bundled VictoriaMetrics or victoriametrics.external.url, not both" -}}{{- end -}}
{{- range $name := list "redis" "etcd" -}}
  {{- $svc := index $.Values $name -}}
  {{- $external := or $svc.external.host $svc.external.endpoints -}}
  {{- if and $svc.enabled $external -}}{{- fail (printf "Choose bundled %s or its external endpoint, not both" $name) -}}{{- end -}}
  {{- if and $svc.enabled $svc.tls.existingSecret -}}{{- fail (printf "Bundled %s does not configure server TLS; use an external service for TLS" $name) -}}{{- end -}}
  {{- if and $svc.enabled (ne $name "redis") (or $svc.auth.existingSecret $svc.auth.username) -}}{{- fail (printf "Bundled %s is a single instance without client authentication; configure an external service for authenticated access" $name) -}}{{- end -}}
  {{- if ne (empty $svc.tls.certKey) (empty $svc.tls.keyKey) -}}{{- fail (printf "%s.tls.certKey and keyKey must be set together" $name) -}}{{- end -}}
  {{- if and (or $svc.tls.certKey $svc.tls.keyKey) (not $svc.tls.existingSecret) -}}{{- fail (printf "%s.tls.existingSecret is required for client TLS certificates" $name) -}}{{- end -}}
{{- end -}}
{{- if and .Values.redis.enabled .Values.redis.tls.enabled -}}{{- fail "Bundled Redis does not configure TLS; redis.tls.enabled is for external Redis" -}}{{- end -}}
{{- if and .Values.redis.enabled .Values.redis.auth.username -}}{{- fail "Bundled Redis uses the default user; redis.auth.username must be empty" -}}{{- end -}}
{{- range $name := list "postgresql" "redis" "etcd" -}}
{{- $svc := index $.Values $name -}}
{{- if and $svc.persistence.existingClaim (not $svc.persistence.enabled) -}}{{- fail (printf "%s.persistence.enabled must be true when existingClaim is set" $name) -}}{{- end -}}
{{- end -}}
{{- if and .Values.persistence.existingClaim (not .Values.persistence.enabled) -}}{{- fail "persistence.enabled must be true when persistence.existingClaim is set" -}}{{- end -}}
{{- if and (has .Values.postgresql.tls.sslMode (list "verify-ca" "verify-full")) (not .Values.postgresql.tls.existingSecret) -}}{{- fail "PostgreSQL verify-ca/verify-full requires postgresql.tls.existingSecret with a CA certificate" -}}{{- end -}}
{{- if and .Values.victoriametrics.external.url (not (regexMatch "^https?://[^[:space:]]+$" .Values.victoriametrics.external.url)) -}}{{- fail "victoriametrics.external.url must be an http(s) URL" -}}{{- end -}}
{{- if eq (int .Values.service.httpPort) (int .Values.service.mtlsPort) -}}{{- fail "service.httpPort and service.mtlsPort must differ" -}}{{- end -}}
{{- if ne (empty .Values.postgresql.tls.certKey) (empty .Values.postgresql.tls.keyKey) -}}{{- fail "postgresql.tls.certKey and keyKey must be set together" -}}{{- end -}}
{{- if and (or .Values.postgresql.tls.certKey .Values.postgresql.tls.keyKey) (not .Values.postgresql.tls.existingSecret) -}}{{- fail "postgresql.tls.existingSecret is required for client TLS certificates" -}}{{- end -}}
{{- end -}}

{{- define "armhub.redisImage" -}}
{{- default (ternary "valkey/valkey:8-alpine" "redis:7.4-alpine" (eq .Values.redis.engine "valkey")) .Values.redis.image -}}
{{- end -}}
