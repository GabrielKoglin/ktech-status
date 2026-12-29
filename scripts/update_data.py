"""Atualiza data/status.json e data/history.json com o resultado de uma rodada de checagem.

Entrada: arquivo TSV com "id<TAB>http_code<TAB>ms" por serviço (gerado por check.sh).
Os serviços com "kind": "email" não têm URL: a linha deles vem de check_email.py (200 = no ar).

O histórico guarda, por serviço e por dia (UTC), os segundos em que o serviço esteve no ar e
fora do ar: [segundos_no_ar, segundos_fora]. O intervalo entre a checagem anterior gravada e a
atual é atribuído ao estado anterior. Isso funciona porque o workflow só deixa de gravar quando
nada mudou, então entre duas checagens gravadas o estado foi o mesmo.

Saída extra: escreve "changed=true|false" em $GITHUB_OUTPUT (se existir) e na tela.
"""

import json
import os
import sys
from datetime import datetime, timedelta, timezone

DATA_DIR = "data"
STATUS_FILE = os.path.join(DATA_DIR, "status.json")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
KEEP_DAYS = 90
# Intervalo maior que isto (cron parado, repositório desligado) fica como "sem dados".
MAX_GAP = timedelta(hours=3)


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def add_interval(days, start, end, ok):
    """Soma o intervalo [start, end) no dia certo, dividindo na virada do dia (UTC)."""
    cur = start
    while cur < end:
        next_day = datetime(cur.year, cur.month, cur.day, tzinfo=timezone.utc) + timedelta(days=1)
        part_end = min(end, next_day)
        key = cur.strftime("%Y-%m-%d")
        up, down = days.get(key, [0, 0])
        secs = int(round((part_end - cur).total_seconds()))
        if ok:
            up += secs
        else:
            down += secs
        days[key] = [up, down]
        cur = part_end


def main():
    results_path = sys.argv[1]
    now = datetime.now(timezone.utc).replace(microsecond=0)

    with open("services.json", encoding="utf-8") as f:
        services = json.load(f)

    results = {}
    with open(results_path, encoding="utf-8") as f:
        for line in f:
            parts = line.strip().split("\t")
            if len(parts) == 3:
                results[parts[0]] = (parts[1], int(parts[2] or 0))

    prev = load(STATUS_FILE, {})
    prev_services = {s["id"]: s for s in prev.get("services", [])}
    history = load(HISTORY_FILE, {}).get("services", {})

    # 1) Atribui o intervalo desde a última checagem gravada ao estado anterior.
    if prev.get("checked_at"):
        prev_time = parse_iso(prev["checked_at"])
        if timedelta(0) < now - prev_time <= MAX_GAP:
            for sid, s in prev_services.items():
                add_interval(history.setdefault(sid, {}), prev_time, now, s["ok"])

    # 2) Novo status.
    changed = not prev
    new_services = []
    for s in services:
        if s.get("kind") == "email" and s["id"] not in results:
            # O vigia de e-mail não trouxe este grupo (falhou ou não está configurado):
            # mantém o que já havia; sem histórico, o serviço não aparece.
            if s["id"] in prev_services:
                new_services.append(prev_services[s["id"]])
            continue
        code, ms = results.get(s["id"], ("000", 0))
        ok = code == "200"
        old = prev_services.get(s["id"])
        if old is None or old["ok"] != ok:
            changed = True
            since = iso(now)
        else:
            since = old.get("since", iso(now))
        new_services.append({
            "id": s["id"],
            "name": s["name"],
            "url": s.get("url", ""),
            "ok": ok,
            "code": int(code) if code.isdigit() else 0,
            "ms": ms,
            "since": since,
        })

    if set(prev_services) != {s["id"] for s in new_services}:
        changed = True

    # 3) Corta o histórico em 90 dias e remove serviços que saíram da lista.
    cutoff = (now - timedelta(days=KEEP_DAYS - 1)).strftime("%Y-%m-%d")
    ids = [s["id"] for s in services]
    history = {
        sid: {d: v for d, v in sorted(history.get(sid, {}).items()) if d >= cutoff}
        for sid in ids
    }

    os.makedirs(DATA_DIR, exist_ok=True)
    with open(STATUS_FILE, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"checked_at": iso(now), "services": new_services}, f, ensure_ascii=False, indent=2)
        f.write("\n")

    # Uma linha por serviço: arquivo pequeno e diff legível.
    lines = [f'    {json.dumps(sid)}: {json.dumps(history[sid], separators=(",", ":"))}' for sid in ids]
    with open(HISTORY_FILE, "w", encoding="utf-8", newline="\n") as f:
        f.write('{\n  "updated": "' + iso(now) + '",\n  "services": {\n')
        f.write(",\n".join(lines))
        f.write("\n  }\n}\n")

    flag = "true" if changed else "false"
    print(f"changed={flag}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as f:
            f.write(f"changed={flag}\n")


if __name__ == "__main__":
    main()
