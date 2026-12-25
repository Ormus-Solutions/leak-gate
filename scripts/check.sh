#!/usr/bin/env bash
# The gate of this repo: syntax, the tests, and a scrub of the tracked files.
# Needs python3 and git. Installs nothing and writes only under a temporary folder.
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1

echo "== syntax"
for f in src/leak_gate/*.py tests/*.py; do
  python3 -c 'import ast, sys; ast.parse(open(sys.argv[1], encoding="utf-8").read(), sys.argv[1])' "$f"
done
echo "ok: $(ls src/leak_gate/*.py tests/*.py | wc -l) files parse"

echo "== tests"
python3 -m unittest discover -s tests

echo "== scrub"
# No home path, private address or mail address may sit in a file of this repo.
files="$(git ls-files 2>/dev/null || true)"
[[ -n "$files" ]] || files="$(find . -type f -not -path './.git/*' -not -name '*.pyc')"
bad="$(printf '%s\n' "$files" | grep -v '^scripts/check.sh$' | xargs grep -nIE \
  '/home/[a-z]|/Users/[A-Za-z]|\b100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]+\.[0-9]+|\b192\.168\.|\b10\.[0-9]+\.[0-9]+\.[0-9]+|[A-Za-z0-9._-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}' || true)"
if [[ -n "$bad" ]]; then echo "$bad"; echo "FAIL: scrub"; exit 1; fi
echo "ok: $(printf '%s\n' "$files" | wc -l) files scrubbed"
echo "GATE OK"
