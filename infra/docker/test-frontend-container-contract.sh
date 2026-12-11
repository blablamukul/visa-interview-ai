#!/usr/bin/env bash

set -o errexit
set -o nounset
set -o pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
work_dir="$(mktemp -d)"

cleanup() {
  rm -rf "$work_dir"
}
trap cleanup EXIT

mkdir -p "$work_dir/bin"
cat >"$work_dir/bin/curl" <<'EOF'
#!/usr/bin/env bash
set -o errexit
set -o nounset
set -o pipefail
if [[ "${FAKE_FRONTEND_LOGIN:-good}" == "good" ]]; then
  printf '%s\n' '<!doctype html><html><head><link rel="stylesheet" href="/app.css"></head><body><h1>Sign in</h1><button>Continue with Google</button></body></html>'
else
  printf '%s\n' '<div role="status">Checking your account</div>'
fi
EOF
chmod +x "$work_dir/bin/curl"

PATH="$work_dir/bin:$PATH" FAKE_FRONTEND_LOGIN=good \
  bash "$SCRIPT_DIR/assert-frontend-login.sh" https://visavoice.example.test >/dev/null

if PATH="$work_dir/bin:$PATH" FAKE_FRONTEND_LOGIN=bad \
  bash "$SCRIPT_DIR/assert-frontend-login.sh" https://visavoice.example.test \
  >"$work_dir/bad.stdout" 2>"$work_dir/bad.stderr"; then
  printf '%s\n' 'Frontend login assertion accepted the protected-route shell.' >&2
  exit 1
fi
grep -Fq 'missing the root HTML document' "$work_dir/bad.stderr"

for dockerfile in \
  "$REPO_ROOT/frontend/Dockerfile" \
  "$SCRIPT_DIR/frontend.Dockerfile"; do
  grep -Fq 'WORKDIR /workspace' "$dockerfile"
  if grep -Fq 'WORKDIR /app' "$dockerfile"; then
    printf 'Frontend Dockerfile aliases the Next project root with the /app route: %s\n' \
      "$dockerfile" >&2
    exit 1
  fi
done

grep -Fq 'assert-frontend-login.sh' "$SCRIPT_DIR/container-smoke.sh"
grep -Fq 'assert-frontend-login.sh' "$REPO_ROOT/infra/gcp/smoke-test.sh"

printf '%s\n' 'Frontend container login contract passed.'
