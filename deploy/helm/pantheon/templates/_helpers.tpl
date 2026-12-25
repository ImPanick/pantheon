{{/*
Names and labels.

Every pod here says `enableServiceLinks: false` (`B2752`). Kubernetes otherwise
gives each container a variable per Service in the namespace, named after the
Service, and a release called `pantheon` turns those into Pantheon's own names:
the Service `pantheon-workstation` became PANTHEON_WORKSTATION_PORT, the daemon
read `tcp://10.43.251.57:7040` as its port, and the workstation never started.
Services are found by DNS name, so nothing here reads those variables.
*/}}
{{- define "pantheon.fullname" -}}
{{- if contains .Chart.Name .Release.Name -}}
{{- .Release.Name | trunc 50 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name .Chart.Name | trunc 50 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "pantheon.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/* Selector labels for one component: (dict "ctx" $ "component" "app") */}}
{{- define "pantheon.selector" -}}
app.kubernetes.io/name: {{ .ctx.Chart.Name }}
app.kubernetes.io/instance: {{ .ctx.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end -}}

{{/* A release image: (dict "ctx" $ "repository" "pantheon" "suffix" "-debian") */}}
{{- define "pantheon.image" -}}
{{- $tag := default .ctx.Chart.AppVersion .ctx.Values.image.tag -}}
{{- printf "%s/%s:%s%s" .ctx.Values.image.registry .repository $tag (default "" .suffix) -}}
{{- end -}}

{{- define "pantheon.pgid" -}}
{{- .Values.app.env.PGID | default "1000" | int -}}
{{- end -}}

{{- define "pantheon.pairingSecret" -}}
{{- printf "%s-pairing" (include "pantheon.fullname" .) -}}
{{- end -}}

{{/*
The pairing tokens: the key in the Secret, and the directory the app reads it
from (the paths compose mounts its pairing volumes on, `docker-compose.yml`).
*/}}
{{- define "pantheon.pairingDirs" -}}
workstation: /workstation-pairing
workstation-net: /workstation-net-pairing
workstation-vm: /workstation-vm-pairing
android-vm: /android-pairing
workstation-debian: /workstation-debian-pairing
workstation-fedora: /workstation-fedora-pairing
workstation-rocky: /workstation-rocky-pairing
{{- end -}}

{{/*
An init container that copies tokens from the Secret into the daemon's own
writable pairing directories: each daemon makes its directory root:<PGID> 0750
and its token 0640 (`workstation/__main__.py`, `secure_pairing`), which a
Secret's read-only mount refuses. A token already there is the one it keeps
(`workstation/agentd.py`, `load_or_create_token`).
(dict "ctx" $ "image" "<image>" "keys" (list "workstation-net" ...))
*/}}
{{- define "pantheon.pairingInit" -}}
- name: pairing
  image: {{ .image }}
  imagePullPolicy: {{ .ctx.Values.image.pullPolicy }}
  command: ["/bin/sh", "-c"]
  args:
    - |
      set -eu
      for key in {{ join " " .keys }}; do
        mkdir -p "/pairing/$key"
        cp "/pairing-secret/$key" "/pairing/$key/token"
      done
  volumeMounts:
    - name: pairing-secret
      mountPath: /pairing-secret
      readOnly: true
    {{- range .keys }}
    - name: pairing-{{ . }}
      mountPath: /pairing/{{ . }}
    {{- end }}
{{- end -}}

{{/* KVM for one container: resources, security context. (dict "ctx" $ "resources" <map>) */}}
{{- define "pantheon.kvmResources" -}}
{{- $res := deepCopy (default (dict) .resources) -}}
{{- if eq .ctx.Values.kvm.mode "devicePlugin" -}}
{{- $limits := default (dict) $res.limits -}}
{{- $_ := set $limits .ctx.Values.kvm.resourceName "1" -}}
{{- $_ := set $res "limits" $limits -}}
{{- end -}}
{{- if $res }}
resources:
  {{- toYaml $res | nindent 2 }}
{{- end }}
{{- end -}}

{{- define "pantheon.kvmPlacement" -}}
{{- with .Values.kvm.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.kvm.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* A PersistentVolumeClaim kept across uninstall: (dict "ctx" $ "name" n "size" s "storageClass" c "accessModes" m) */}}
{{- define "pantheon.pvc" -}}
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: {{ .name }}
  labels:
    {{- include "pantheon.labels" .ctx | nindent 4 }}
  annotations:
    helm.sh/resource-policy: keep
spec:
  accessModes:
    {{- toYaml (default (list "ReadWriteOnce") .accessModes) | nindent 4 }}
  {{- with .storageClass }}
  storageClassName: {{ . }}
  {{- end }}
  resources:
    requests:
      storage: {{ .size }}
{{- end -}}
