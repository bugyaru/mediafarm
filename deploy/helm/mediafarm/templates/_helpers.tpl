{{/*
Имя чарта сOverride
*/}}
{{- define "mf.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "mf.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name (include "mf.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "mf.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "mf.labels" -}}
helm.sh/chart: {{ include "mf.chart" . }}
app.kubernetes.io/name: {{ include "mf.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/part-of: mediafarm
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "mf.selectorLabels" -}}
app.kubernetes.io/name: {{ include "mf.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
mf.image: (dict "root" $ "name" "<ui|watcher|workerCpu|workerCuda|migrations>")
Общий image.{repository,tag} переопределяется точечно: <component>.image.{repository,name,tag}.
*/}}
{{- define "mf.image" -}}
{{- $root := .root -}}
{{- $key := .key -}}
{{- $g := $root.Values.image -}}
{{- $comp := index $root.Values $key -}}
{{- $over := dict -}}
{{- if and (kindIs "map" $comp) (hasKey $comp "image") -}}
{{-   $over = $comp.image | default dict -}}
{{- end -}}
{{- $repo := default $g.repository (get $over "repository") -}}
{{- $name := default (index $g.names $key) (get $over "name") -}}
{{- $tag := default $g.tag (get $over "tag") -}}
{{- printf "%s/%s:%s" $repo $name $tag -}}
{{- end -}}

{{/*
Аннотации pod template: контрольные суммы ConfigMap/Secret (rollout при смене конфига)
+ пользовательские podAnnotations. Контекст: (dict "root" $ "extra" .Values.<comp>.podAnnotations)
*/}}
{{- define "mf.podAnnotations" -}}
checksum/config: {{ include (print .root.Template.BasePath "/configmap.yaml") .root | sha256sum }}
{{- if not .root.Values.existingSecret }}
checksum/secret: {{ include (print .root.Template.BasePath "/secret.yaml") .root | sha256sum }}
{{- end }}
{{- with .extra }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/*
nodeSelector/tolerations/affinity одного компонента. Контекст: .Values.<component>
*/}}
{{- define "mf.scheduling" -}}
{{- with .nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "mf.imagePullSecrets" -}}
{{- with .Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* envFrom: ConfigMap + Secret (или existingSecret) */}}
{{- define "mf.envFrom" -}}
- configMapRef: {name: {{ include "mf.fullname" . }}-config}
- secretRef: {name: {{ include "mf.secretName" . }}}
{{- end -}}

{{/* Secret: существующий (existingSecret) или созданный чартом */}}
{{- define "mf.secretName" -}}
{{- if .Values.existingSecret -}}
{{- .Values.existingSecret -}}
{{- else -}}
{{- include "mf.fullname" . }}-secrets
{{- end -}}
{{- end -}}
