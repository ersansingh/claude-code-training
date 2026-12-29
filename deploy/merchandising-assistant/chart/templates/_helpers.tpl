{{/* Implements: T-141 */}}
{{- define "ma.name" -}}{{ .Chart.Name }}{{- end -}}

{{- define "ma.selectorLabels" -}}
app.kubernetes.io/name: {{ include "ma.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "ma.labels" -}}
{{ include "ma.selectorLabels" . }}
app.kubernetes.io/version: {{ .Values.image.tag | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{/* Immutable image reference: refuses empty or mutable tags. */}}
{{- define "ma.image" -}}
{{- $tag := required "image.tag is required: it is set by the promotion PR to a git commit SHA" .Values.image.tag -}}
{{- if or (eq $tag "latest") (not (regexMatch "^[0-9a-f]{7,40}$|^sha256:[0-9a-f]{64}$" $tag)) -}}
{{- fail (printf "image.tag %q must be a git commit SHA or an image digest" $tag) -}}
{{- end -}}
{{- $repo := required "image.repository is required" .Values.image.repository -}}
{{- if hasPrefix "sha256:" $tag -}}{{ $repo }}@{{ $tag }}{{- else -}}{{ $repo }}:{{ $tag }}{{- end -}}
{{- end -}}

{{- define "ma.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "ma.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
privileged: false
capabilities:
  drop: ["ALL"]
{{- end -}}

{{/*
Environment of one workload. Call with (dict "root" $ "env" <map> "dbUser" <login> "secrets" <name or "">
"pipeline" <bool>).
*/}}
{{- define "ma.env" -}}
{{- $root := .root -}}
{{- range $name, $value := merge (deepCopy .env) $root.Values.config }}
- name: {{ $name }}
  value: {{ $value | quote }}
{{- end }}
- name: MA_CODE_VERSION   # recorded in every answer's provenance
  value: {{ $root.Values.image.tag | quote }}
- name: MA_DB_USER
  value: {{ .dbUser | quote }}
{{- if .pipeline }}
- name: MA_WORKLOAD
  value: pipeline
{{- end }}
{{- if and .secrets $root.Values.secrets.enabled }}
{{- range index $root.Values.secrets .secrets }}
- name: {{ .env }}
  valueFrom:
    secretKeyRef:
      name: {{ include "ma.name" $root }}-{{ $.secrets }}-secrets
      key: {{ .key }}
{{- end }}
{{- end }}
{{- end -}}

{{/* Volumes and mounts. Call with (dict "root" $ "secrets" <name or "">). */}}
{{- define "ma.volumes" -}}
- name: tmp
  emptyDir:
    sizeLimit: {{ .root.Values.tmpSizeLimit }}
{{- if and .secrets .root.Values.secrets.enabled (index .root.Values.secrets .secrets) }}
- name: secrets
  csi:
    driver: secrets-store.csi.k8s.io
    readOnly: true
    volumeAttributes:
      secretProviderClass: {{ include "ma.name" .root }}-{{ .secrets }}
{{- end }}
{{- end -}}

{{- define "ma.volumeMounts" -}}
- name: tmp
  mountPath: /tmp
{{- if and .secrets .root.Values.secrets.enabled (index .root.Values.secrets .secrets) }}
- name: secrets
  mountPath: /mnt/secrets
  readOnly: true
{{- end }}
{{- end -}}

{{/*
Pod spec of a run-to-completion job. Call with (dict "root" $ "name" <n> "account" <sa> "dbUser" <login>
"secrets" <name or ""> "command" <list>).
*/}}
{{- define "ma.jobPod" -}}
restartPolicy: Never
serviceAccountName: {{ .account }}
automountServiceAccountToken: false
securityContext:
  {{- include "ma.podSecurityContext" .root | nindent 2 }}
containers:
  - name: {{ .name }}
    image: {{ include "ma.image" .root }}
    imagePullPolicy: {{ .root.Values.image.pullPolicy }}
    command: {{ toJson .command }}
    env:
      {{- include "ma.env" (dict "root" .root "env" .root.Values.jobs.env "dbUser" .dbUser "secrets" .secrets "pipeline" true) | nindent 6 }}
    securityContext:
      {{- include "ma.containerSecurityContext" .root | nindent 6 }}
    resources:
      {{- toYaml .root.Values.jobs.resources | nindent 6 }}
    volumeMounts:
      {{- include "ma.volumeMounts" (dict "root" .root "secrets" .secrets) | nindent 6 }}
volumes:
  {{- include "ma.volumes" (dict "root" .root "secrets" .secrets) | nindent 2 }}
{{- end -}}
