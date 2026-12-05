#!/usr/bin/env bash
set -euo pipefail

# Packages a prebuilt Chromium WebRTC Android AAR into a Sonatype Central Portal
# bundle (with POM, stub sources/javadoc jars, GPG .asc signatures, and
# MD5/SHA1/SHA256/SHA512 checksums) and uploads it to Maven Central.
#
# Usage:
#   MAVEN_CENTRAL_USERNAME=... MAVEN_CENTRAL_PASSWORD=... \
#     ./maven/publish-maven-central.sh <version> <aar-path>
#   # or with a pre-encoded Bearer token (or user:pass token):
#   MAVEN_CENTRAL_TOKEN=... ./maven/publish-maven-central.sh <version> <aar-path>
#
# Optional environment variables:
#   PUBLISHING_TYPE   AUTOMATIC (default) or USER_MANAGED
#   GPG_KEY_ID        Specific GPG key ID/fingerprint to sign with
#   GPG_PASSPHRASE    Passphrase for headless CI GPG signing
#   DRY_RUN           Set to 1 to build/verify the bundle locally without uploading

if [[ $# -ne 2 ]]; then
  echo "Usage: $0 <version> <aar-path>" >&2
  exit 1
fi

VERSION="$1"
AAR_PATH="$2"

if [[ ! -f "${AAR_PATH}" ]]; then
  echo "Error: AAR file not found at '${AAR_PATH}'" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
POM_TEMPLATE="${SCRIPT_DIR}/pom.xml.template"
if [[ ! -f "${POM_TEMPLATE}" ]]; then
  echo "Error: POM template not found at '${POM_TEMPLATE}'" >&2
  exit 1
fi

GROUP_ID="io.github.qusaieilouti99"
GROUP_PATH="io/github/qusaieilouti99"
ARTIFACT_ID="nitro-webrtc-android"
PUBLISHING_TYPE="${PUBLISHING_TYPE:-AUTOMATIC}"
DRY_RUN="${DRY_RUN:-0}"

if [[ "${DRY_RUN}" != "1" ]]; then
  if [[ -z "${MAVEN_CENTRAL_TOKEN:-}" ]]; then
    : "${MAVEN_CENTRAL_USERNAME:?MAVEN_CENTRAL_TOKEN or MAVEN_CENTRAL_USERNAME must be set}"
    : "${MAVEN_CENTRAL_PASSWORD:?MAVEN_CENTRAL_TOKEN or MAVEN_CENTRAL_PASSWORD must be set}"
  fi
fi

for cmd in gpg zip curl base64; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "Error: required tool '${cmd}' is not installed." >&2
    exit 1
  fi
done

if command -v jar >/dev/null 2>&1; then
  JAR_TOOL="jar"
else
  JAR_TOOL="zip"
fi

compute_md5() {
  if command -v md5sum >/dev/null 2>&1; then
    md5sum "$1" | awk '{print $1}'
  else
    md5 -q "$1"
  fi
}

compute_sha1() {
  if command -v sha1sum >/dev/null 2>&1; then
    sha1sum "$1" | awk '{print $1}'
  else
    shasum -a 1 "$1" | awk '{print $1}'
  fi
}

compute_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

compute_sha512() {
  if command -v sha512sum >/dev/null 2>&1; then
    sha512sum "$1" | awk '{print $1}'
  else
    shasum -a 512 "$1" | awk '{print $1}'
  fi
}

sign_file() {
  local target="$1"
  local gpg_args=(--batch --yes --armor --detach-sign)
  if [[ -n "${GPG_KEY_ID:-}" ]]; then
    gpg_args+=(--local-user "${GPG_KEY_ID}")
  fi
  if [[ -n "${GPG_PASSPHRASE:-}" ]]; then
    gpg_args+=(--pinentry-mode loopback --passphrase "${GPG_PASSPHRASE}")
  fi
  gpg "${gpg_args[@]}" --output "${target}.asc" "${target}"
}

write_checksums() {
  local target="$1"
  printf '%s' "$(compute_md5 "${target}")" > "${target}.md5"
  printf '%s' "$(compute_sha1 "${target}")" > "${target}.sha1"
  printf '%s' "$(compute_sha256 "${target}")" > "${target}.sha256"
  printf '%s' "$(compute_sha512 "${target}")" > "${target}.sha512"
}

WORK_DIR="$(mktemp -d)"
trap 'rm -rf "${WORK_DIR}"' EXIT

STAGE_DIR="${WORK_DIR}/stage"
ARTIFACT_DIR="${STAGE_DIR}/${GROUP_PATH}/${ARTIFACT_ID}/${VERSION}"
mkdir -p "${ARTIFACT_DIR}"

BASE_NAME="${ARTIFACT_ID}-${VERSION}"
AAR_OUT="${ARTIFACT_DIR}/${BASE_NAME}.aar"
POM_OUT="${ARTIFACT_DIR}/${BASE_NAME}.pom"
SOURCES_OUT="${ARTIFACT_DIR}/${BASE_NAME}-sources.jar"
JAVADOC_OUT="${ARTIFACT_DIR}/${BASE_NAME}-javadoc.jar"

cp "${AAR_PATH}" "${AAR_OUT}"

ESCAPED_VERSION="${VERSION//&/\\&}"
sed "s|__VERSION__|${ESCAPED_VERSION}|g" "${POM_TEMPLATE}" > "${POM_OUT}"

STUB_SRC_DIR="${WORK_DIR}/stub-sources"
STUB_DOC_DIR="${WORK_DIR}/stub-javadoc"
mkdir -p "${STUB_SRC_DIR}/META-INF" "${STUB_DOC_DIR}/META-INF"

cat > "${STUB_SRC_DIR}/README.txt" <<EOF
${GROUP_ID}:${ARTIFACT_ID}:${VERSION}

This artifact packages prebuilt upstream Chromium WebRTC Android binaries
with minimal additive C-ABI plugin bridges (NitroFrameCryptorBridge v2 and
NitroEncodedFrameTransformerBridge v1).

Reproducible build scripts and patches live at:
https://github.com/qusaieilouti99/nitro-ui-webrtc-xcframework
EOF

cat > "${STUB_DOC_DIR}/README.txt" <<EOF
${GROUP_ID}:${ARTIFACT_ID}:${VERSION}

Upstream Chromium WebRTC Android API documentation and NitroUI integration
docs live at:
https://github.com/qusaieilouti99/nitro-ui-webrtc
EOF

if [[ "${JAR_TOOL}" == "jar" ]]; then
  jar cf "${SOURCES_OUT}" -C "${STUB_SRC_DIR}" .
  jar cf "${JAVADOC_OUT}" -C "${STUB_DOC_DIR}" .
else
  (cd "${STUB_SRC_DIR}" && zip -qr "${SOURCES_OUT}" .)
  (cd "${STUB_DOC_DIR}" && zip -qr "${JAVADOC_OUT}" .)
fi

for artifact in "${AAR_OUT}" "${POM_OUT}" "${SOURCES_OUT}" "${JAVADOC_OUT}"; do
  write_checksums "${artifact}"
  if [[ "${DRY_RUN}" == "1" && -z "${GPG_KEY_ID:-}" ]]; then
    if gpg --list-secret-keys --with-colons 2>/dev/null | grep -q '^sec:'; then
      sign_file "${artifact}"
    else
      echo "DRY_RUN: skipping GPG signature for $(basename "${artifact}") (no secret key found)"
    fi
  else
    sign_file "${artifact}"
  fi
done

BUNDLE_ZIP="${WORK_DIR}/${BASE_NAME}-bundle.zip"
(cd "${STAGE_DIR}" && zip -qr "${BUNDLE_ZIP}" io)

echo "Built Maven Central bundle: ${BUNDLE_ZIP}"
if [[ "${DRY_RUN}" == "1" ]]; then
  echo "DRY_RUN=1 set; listing bundle contents and skipping upload:"
  unzip -l "${BUNDLE_ZIP}"
  exit 0
fi

if [[ -n "${MAVEN_CENTRAL_TOKEN:-}" ]]; then
  if [[ "${MAVEN_CENTRAL_TOKEN}" == *:* ]]; then
    AUTH_TOKEN="$(printf '%s' "${MAVEN_CENTRAL_TOKEN}" | base64 | tr -d '\r\n')"
  else
    AUTH_TOKEN="${MAVEN_CENTRAL_TOKEN}"
  fi
else
  AUTH_TOKEN="$(printf '%s:%s' "${MAVEN_CENTRAL_USERNAME}" "${MAVEN_CENTRAL_PASSWORD}" | base64 | tr -d '\r\n')"
fi

UPLOAD_URL="https://central.sonatype.com/api/v1/publisher/upload?name=${BASE_NAME}&publishingType=${PUBLISHING_TYPE}"

echo "Uploading ${GROUP_ID}:${ARTIFACT_ID}:${VERSION} to Sonatype Central Portal (${PUBLISHING_TYPE})..."
DEPLOYMENT_ID="$(curl --silent --show-error --fail-with-body \
  -X POST "${UPLOAD_URL}" \
  -H "Authorization: Bearer ${AUTH_TOKEN}" \
  -F "bundle=@${BUNDLE_ZIP}")"

echo "Upload succeeded! Sonatype Central Portal deployment ID: ${DEPLOYMENT_ID}"
echo "Track status at: https://central.sonatype.com/publishing/deployments"
