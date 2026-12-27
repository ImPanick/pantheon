#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# `B2753`. What happens to a published image after its architectures are built:
# they are joined under one name, each is checked to still carry its list of
# contents (SBOM) and its build record (provenance), and the result is signed.
# docker-publish.yml's merge job runs these steps on a release; its pull-request
# job runs the same ones on a small image, in a registry of its own.
#
#     release-image.sh join  IMAGE DIGEST_DIR TAG...   prints the joined digest
#     release-image.sh check IMAGE@sha256:...          every platform has both
#     release-image.sh sbom  IMAGE@sha256:... PREFIX   PREFIX-linux-amd64.spdx.json, ...
#     release-image.sh sign  IMAGE@sha256:...          keyless, or with COSIGN_KEY
#     release-image.sh prove REGISTRY/NAME             all of it, on a small image
#
# Needs docker buildx, jq and cosign 3. `prove` needs a registry it may write to
# and says nothing to anybody else: it signs with a key it makes and throws
# away, and writes to no public log. To run it by hand:
#
#     docker run -d --rm --name proof-registry -p 5000:5000 registry:3
#     docker buildx create --name proof --driver-opt network=host
#     BUILDX_BUILDER=proof .github/scripts/release-image.sh prove localhost:5000/proof
set -euo pipefail

usage() { sed -n '3,22p' "$0"; exit 2; }

# The platforms of an index, without the attestations that hang beside them.
platforms() {
  docker buildx imagetools inspect --raw "$1" | jq -r '
    .manifests[]? | select(.platform.os != "unknown")
    | .platform | "\(.os)/\(.architecture)"'
}

# One platform's attestation. buildx answers with a map of platforms, or with
# the thing itself when there is one platform.
attestation() {
  docker buildx imagetools inspect "$1" --format "{{json .$2}}" \
    | jq -c --arg p "$3" 'if type == "object" and has($p) then .[$p] else . end'
}

join() {
  local image="$1" from="$2" args=() one out
  shift 2
  for one in "$from"/*; do args+=("$image@sha256:$(basename "$one")"); done
  # Checked before anything gets a name people pull.
  for one in "${args[@]}"; do check "$one" >&2 || return 1; done
  out="$(mktemp)"
  docker buildx imagetools create "${@/#/--tag=}" --metadata-file "$out" "${args[@]}" >&2
  jq -r '.["containerimage.descriptor"].digest' "$out"
  rm -f "$out"
}

check() {
  local platform found=0
  for platform in $(platforms "$1"); do
    found=1
    attestation "$1" SBOM "$platform" \
      | jq -e '(.SPDX.packages // []) | length > 0' >/dev/null \
      || { echo "$1 has no list of contents (SBOM) for $platform" >&2; return 1; }
    # `mode=max` is the one that records the build's steps. Its place moved
    # between SLSA 0.2 and 1.
    attestation "$1" Provenance "$platform" \
      | jq -e '.SLSA | (.buildDefinition.internalParameters.buildConfig // .buildConfig) != null' >/dev/null \
      || { echo "$1 has no full build record (provenance, mode=max) for $platform" >&2; return 1; }
    echo "  ok      $platform: SBOM and full provenance"
  done
  [ "$found" = 1 ] || { echo "$1 lists no platform" >&2; return 1; }
}

sbom() {
  local platform
  for platform in $(platforms "$1"); do
    attestation "$1" SBOM "$platform" | jq '.SPDX' > "$2-${platform//\//-}.spdx.json"
    jq -e '.spdxVersion' "$2-${platform//\//-}.spdx.json" >/dev/null
    echo "$2-${platform//\//-}.spdx.json"
  done
}

# `--recursive`: the list, and each architecture's image in it, so a pull by
# either digest can be checked. Without COSIGN_KEY the signer is the workflow
# itself: GitHub's identity token, a certificate that lives ten minutes, and an
# entry in Sigstore's public log.
sign() {
  if [ -n "${COSIGN_KEY:-}" ]; then
    cosign sign --yes --recursive --key "$COSIGN_KEY" --signing-config "$COSIGN_SIGNING_CONFIG" \
      --allow-http-registry "$1"
  else
    cosign sign --yes --recursive "$1"
  fi
}

prove() {
  local image="$1" work digest other arch
  work="$(mktemp -d)"
  # shellcheck disable=SC2064  # the folder made now, not whatever it is later
  trap "rm -rf '$work'" EXIT
  export COSIGN_PASSWORD="" COSIGN_KEY="$work/cosign.key" COSIGN_SIGNING_CONFIG="$work/none.json"
  (cd "$work" && cosign generate-key-pair >/dev/null 2>&1)
  # A signing setup that names no certificate authority and no public log.
  cosign signing-config create --out "$COSIGN_SIGNING_CONFIG"

  # One package for the list of contents to find, and nothing to run: it builds
  # for both architectures with no emulator.
  build() {
    local arch built records=(--sbom=true --provenance=mode=max)
    [ "${3:-}" != bare ] || records=(--sbom=false --provenance=mode=min)
    mkdir -p "$work/$1/ctx/usr/lib/python3/site-packages/proof-$2.dist-info" "$work/$1/digests"
    printf 'Metadata-Version: 2.1\nName: proof\nVersion: %s\n' "$2" \
      > "$work/$1/ctx/usr/lib/python3/site-packages/proof-$2.dist-info/METADATA"
    printf 'FROM scratch\nCOPY usr /usr\n' > "$work/$1/ctx/Dockerfile"
    for arch in amd64 arm64; do
      # What docker-publish.yml's build job asks build-push-action for.
      docker buildx build --quiet --platform "linux/$arch" "${records[@]}" \
        --output "type=image,name=$image,push-by-digest=true,name-canonical=true,push=true" \
        --metadata-file "$work/$1/$arch.json" "$work/$1/ctx" >/dev/null
      built="$(jq -r '.["containerimage.digest"]' "$work/$1/$arch.json")"
      touch "$work/$1/digests/${built#sha256:}"
    done
  }
  verify() {
    cosign verify --key "$work/cosign.pub" --insecure-ignore-tlog --allow-http-registry "$@"
  }
  refused() {
    local why="$1"; shift
    if verify "$@" >"$work/out" 2>&1; then
      echo "accepted $why" >&2; return 1
    fi
    echo "  ok      refused: $why ($(grep -v '^WARNING' "$work/out" | grep -v '^$' | head -1 | cut -c1-120))"
  }

  echo "== built for two architectures, joined, contents and build record still there"
  build real 1.0
  digest="$(join "$image" "$work/real/digests" "$image:1.0")"
  check "$image@$digest"
  sbom "$image@$digest" "$work/proof" >/dev/null
  jq -e '.packages[] | select(.name == "proof" and .versionInfo == "1.0")' \
    "$work/proof-linux-arm64.spdx.json" >/dev/null
  echo "  ok      the SBOM names what is in the image"

  build bare 0.9 bare
  if join "$image" "$work/bare/digests" "$image:0.9" >/dev/null 2>"$work/out"; then
    echo "joined an image with no SBOM" >&2; return 1
  fi
  echo "  ok      refused to name an image without them ($(head -1 "$work/out" | cut -d' ' -f2-))"

  echo "== signed, and checked the way an owner would"
  sign "$image@$digest" 2>"$work/sign.log" || { cat "$work/sign.log" >&2; return 1; }
  verify "$image:1.0" >/dev/null 2>&1
  echo "  ok      the name verifies"
  for arch in $(docker buildx imagetools inspect --raw "$image@$digest" \
                | jq -r '.manifests[] | select(.platform.os != "unknown") | .digest'); do
    verify "$image@$arch" >/dev/null 2>&1
  done
  echo "  ok      each architecture's own digest verifies"

  echo "== an image that is not the signed one"
  build tampered 1.1
  other="$(join "$image" "$work/tampered/digests" "$image:1.0")"
  refused "the same name, pointed at another image" "$image:1.0"
  # The registry keeps an image's signatures under a tag made from its digest.
  # Whoever can write there can file the good signature under the bad image.
  replay "$image" "$digest" "$other"
  refused "the signed image's signature, filed under it" "$image@$other"
  (cd "$work" && mkdir else && cd else && cosign generate-key-pair >/dev/null 2>&1)
  mv "$work/else/cosign.pub" "$work/cosign.pub"
  refused "somebody else's key" "$image@$digest"
}

replay() {
  local host="${1%%/*}" name="${1#*/}" body type
  body="$(mktemp)"
  type="$(curl -fsS -o "$body" -w '%{content_type}' -H 'Accept: application/vnd.oci.image.index.v1+json' \
    "http://$host/v2/$name/manifests/${2/:/-}")"
  curl -fsS -o /dev/null -X PUT -H "Content-Type: $type" --data-binary "@$body" \
    "http://$host/v2/$name/manifests/${3/:/-}"
  rm -f "$body"
}

case "${1:-}" in
  join)  [ $# -ge 4 ] || usage; "$@" ;;
  sbom)  [ $# -eq 3 ] || usage; "$@" ;;
  check|sign|prove) [ $# -eq 2 ] || usage; "$@" ;;
  *) usage ;;
esac
