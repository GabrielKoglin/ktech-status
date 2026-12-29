#!/usr/bin/env bash
# Testa cada serviço de services.json com curl e atualiza data/status.json e data/history.json.
# Uso: bash scripts/check.sh   (rodar na raiz do repositório)
# Variáveis opcionais: PYTHON (interpretador), TIMEOUT (segundos por tentativa), RETRY_WAIT.
set -euo pipefail

cd "$(dirname "$0")/.."

TIMEOUT="${TIMEOUT:-10}"
RETRY_WAIT="${RETRY_WAIT:-5}"
UA="ktech-status/1.0 (+https://status.ktechai.com.br)"

if [ -n "${PYTHON:-}" ]; then
  PY="$PYTHON"
elif python3 -c "" >/dev/null 2>&1; then
  PY=python3
else
  PY=python
fi

results="$(mktemp)"
trap 'rm -f "$results"' EXIT

# Lista "id<TAB>url" de cada serviço.
"$PY" -c 'import json,sys
for s in json.load(open(sys.argv[1], encoding="utf-8")):
    print(s["id"] + "\t" + s["url"])' services.json | tr -d '\r' |
while IFS=$'\t' read -r id url; do
  code=000
  ms=0
  for attempt in 1 2; do
    out="$(curl -sS -o /dev/null -w '%{http_code} %{time_total}' \
      --connect-timeout 5 --max-time "$TIMEOUT" -A "$UA" \
      -H 'Cache-Control: no-cache' "$url" 2>/dev/null || true)"
    code="${out%% *}"
    [ -n "$code" ] || code=000
    secs="${out#* }"
    ms="$(awk -v s="${secs:-0}" 'BEGIN { printf "%d", s * 1000 }' 2>/dev/null || echo 0)"
    [ "$code" = "200" ] && break
    [ "$attempt" = "1" ] && sleep "$RETRY_WAIT"
  done
  printf '%s\t%s\t%s\n' "$id" "$code" "$ms" >> "$results"
  echo "$id: HTTP $code (${ms} ms)"
done

"$PY" scripts/update_data.py "$results"
