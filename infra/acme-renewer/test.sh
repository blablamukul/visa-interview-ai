#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=infra/acme-renewer/lib.sh
source "$SCRIPT_DIR/lib.sh"

valid_dns_name '203-0-113-10.sslip.io'
if valid_dns_name '203-0-113-10.sslip.io.invalid.'; then
  printf '%s\n' 'Trailing-dot DNS identifiers must fail closed.' >&2
  exit 1
fi

for script in "$SCRIPT_DIR"/*.sh; do
  bash -n "$script"
done
python3 -m py_compile "$SCRIPT_DIR/state_archive.py"

grep -Fq 'certbot==${CERTBOT_VERSION}' "$SCRIPT_DIR/Dockerfile"
grep -Fq 'CERTBOT_VERSION=5.7.0' "$SCRIPT_DIR/Dockerfile"
grep -Fq 'ACME_DOMAIN=203-0-113-10.sslip.io' "$SCRIPT_DIR/Dockerfile"
grep -Fq -- '--domain "$ACME_DOMAIN"' "$SCRIPT_DIR/entrypoint.sh"
grep -Fq -- '-servername "$ACME_DOMAIN"' "$SCRIPT_DIR/rotate-certificate.sh"
grep -Fq -- '-verify_hostname "$ACME_DOMAIN"' "$SCRIPT_DIR/rotate-certificate.sh"
grep -Fq -- '--resolve "${ACME_DOMAIN}:443:${ACME_EXPECTED_LB_IP}"' \
  "$SCRIPT_DIR/rotate-certificate.sh"
grep -Fq 'attached_certificates=("$new_certificate_name" "${preserved_certificates[@]}")' \
  "$SCRIPT_DIR/rotate-certificate.sh"
grep -Fq 'proxy_update_postcondition_confirmed' "$SCRIPT_DIR/rotate-certificate.sh"
if grep -Eq -- '--ip-address|--required-profile|shortlived' \
  "$SCRIPT_DIR/entrypoint.sh" "$SCRIPT_DIR/Dockerfile"; then
  printf '%s\n' 'DNS issuance must not request the rejected IP or short-lived profile.' >&2
  exit 1
fi
if grep -Eq -- '--insecure|(^|[[:space:]])-k([[:space:]]|$)' \
  "$SCRIPT_DIR/rotate-certificate.sh"; then
  printf '%s\n' 'TLS verification must never use an insecure curl mode.' >&2
  exit 1
fi

test_root="$(mktemp -d)"
trap 'rm -rf "$test_root"' EXIT
fake_bin="$test_root/bin"
mkdir -p "$fake_bin"

cat >"$fake_bin/gcloud" <<'SH'
#!/usr/bin/env bash
set -o errexit
set -o nounset
if [[ "$1 $2" == "storage cp" ]]; then
  args=("$@")
  source_path="${args[${#args[@]}-2]}"
  cp "$source_path" "$FAKE_GCS_OBJECT"
elif [[ "$1 $2" == "storage ls" ]]; then
  [[ -f "$FAKE_GCS_OBJECT" ]]
elif [[ "$1 $2" == "storage rm" ]]; then
  rm -f "$FAKE_GCS_OBJECT"
else
  exit 2
fi
SH
cat >"$fake_bin/curl" <<'SH'
#!/usr/bin/env bash
printf '%s' "$CERTBOT_VALIDATION"
SH
chmod 0555 "$fake_bin/gcloud" "$fake_bin/curl"

export PATH="$fake_bin:$PATH"
export FAKE_GCS_OBJECT="$test_root/challenge"
export CERTBOT_TOKEN="AAAAAAAAAAAAAAAAAAAAAA"
export CERTBOT_VALIDATION="${CERTBOT_TOKEN}.BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
export ACME_CHALLENGE_GCS_URI='gs://example-private-bucket/http-01'
export ACME_DOMAIN='203-0-113-10.sslip.io'
export ACME_EXPECTED_LB_IP='203.0.113.10'
export ACME_HTTP_CHALLENGE_BASE_URL='http://203-0-113-10.sslip.io/.well-known/acme-challenge'
export ACME_PROBE_ATTEMPTS=1
export ACME_PROBE_INTERVAL_SECONDS=0

"$SCRIPT_DIR/auth-hook.sh" >/dev/null
[[ "$(<"$FAKE_GCS_OBJECT")" == "$CERTBOT_VALIDATION" ]]
"$SCRIPT_DIR/cleanup-hook.sh" >/dev/null
[[ ! -e "$FAKE_GCS_OBJECT" ]]

if CERTBOT_TOKEN='invalid' "$SCRIPT_DIR/auth-hook.sh" >/dev/null 2>&1; then
  printf '%s\n' 'Invalid ACME tokens must fail closed.' >&2
  exit 1
fi

state_source="$test_root/state-source"
state_archive="$test_root/state.tar.gz"
state_parent="$test_root/read-only-parent"
state_destination="$state_parent/state"
mkdir -p "$state_source/config" "$state_source/work" "$state_destination"
printf '%s\n' 'account-state' >"$state_source/config/account.txt"
printf '%s\n' 'work-state' >"$state_source/work/work.txt"
python3 "$SCRIPT_DIR/state_archive.py" pack "$state_source" "$state_archive"
chmod 0555 "$state_parent"
python3 "$SCRIPT_DIR/state_archive.py" restore "$state_archive" "$state_destination"
chmod 0755 "$state_parent"
[[ "$(<"$state_destination/config/account.txt")" == 'account-state' ]]
[[ "$(<"$state_destination/work/work.txt")" == 'work-state' ]]

printf '%s\n' 'ACME renewer static and hook tests passed.'
