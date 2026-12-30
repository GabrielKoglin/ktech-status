"""Vigia de e-mail: confere se os domínios ainda recebem e-mail e se cada caixa conhecida existe.

1. MX (a cada rodada): o MX de cada domínio precisa apontar para o provedor esperado.
   Consulta por DNS sobre HTTPS (Cloudflare, com o Google de reserva).
2. Caixas (uma vez por dia; a cada 3 horas enquanto houver falha; na hora com --forcar):
   manda pelo Resend um e-mail curto de teste para cada caixa e, alguns minutos depois, pergunta
   à API do Resend o que aconteceu com cada envio. Entregue = a caixa existe; devolvido
   (bounced) = a caixa sumiu.

   Por que um e-mail de verdade: perguntar direto ao servidor (SMTP até o RCPT TO) não funciona
   a partir do GitHub. A porta 25 ora não sai, e quando sai o Titan recusa quem não tem DNS
   reverso (550 5.7.25). Testado em 29/12/2026.

Resultado por grupo ("email-ktech", "email-clientes"):
  - fora do ar: MX errado/ausente ou alguma caixa devolveu o teste;
  - no ar: tudo conferido;
  - indefinido (sem chave, entrega ainda sem confirmação, DNS fora): mantém o estado anterior e
    conta o teste como "cego"; no terceiro seguido avisa que o vigia não está enxergando.

Os domínios e caixas da KTech ficam em email.json. Os de clientes vêm do segredo EMAIL_CLIENTES
(mesmo formato da lista "dominios") e nunca aparecem na tela, no data/email.json nem na página.

Uso:
  python scripts/check_email.py --resultados <tsv>   # rodada normal (chamada pelo check.sh)
  python scripts/check_email.py --mostrar            # só mostra o MX; não grava, não avisa, não envia
  opções: --forcar (testa as caixas agora), --nomes (mostra os nomes dos clientes; só no PC)

Variáveis: EMAIL_CLIENTES, RESEND_API_KEY (acesso total: precisa ler os envios), NTFY_URL,
ALERTA_EMAIL, ALERTA_REMETENTE.
"""

import argparse
import json
import re
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(ROOT, "email.json")
STATE_FILE = os.path.join(ROOT, "data", "email.json")

UA = "ktech-status/1.0 (+https://status.ktechai.com.br)"
RESEND_URL = "https://api.resend.com/emails"
SENDER = "Vigia KTech AI <nao-responda@ktechai.com.br>"
SUBJECT = "[vigia-ktech] teste diario de recebimento"
BODY = (
    "Teste automático de recebimento da KTech AI.\n\n"
    "Esta mensagem só confere, uma vez por dia, que esta caixa de e-mail continua recebendo.\n"
    "Não precisa responder nem guardar: pode apagar.\n"
)
# Teste das caixas: uma vez por dia (23h30 e não 24h: o cron atrasa); a cada 3 h enquanto houver falha.
EVERY_NORMAL = timedelta(hours=23, minutes=30)
EVERY_FAILING = timedelta(hours=3)
API_PAUSE = 0.6        # o Resend aceita 2 chamadas por segundo
FIRST_WAIT = 60        # espera antes da primeira consulta
POLL_WAIT = 30
POLL_LIMIT = 270       # desiste de esperar a entrega depois disto
BLIND_ALERT = 3
CLIENT_GROUP = "email-clientes"
NEEDS_FULL_KEY = "a chave do Resend não permite consultar envios (precisa ser de acesso total)"

OK, REFUSED, UNKNOWN = "aceita", "recusa", "indefinido"
DELIVERED = ("delivered", "opened", "clicked", "complained")
BOUNCED = ("bounced", "suppressed")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# ---------- DNS ----------

def doh_mx(domain):
    """Devolve (servidores MX em ordem de prioridade, erro). Lista None = não deu para consultar."""
    urls = (
        "https://cloudflare-dns.com/dns-query?type=MX&name=",
        "https://dns.google/resolve?type=MX&name=",
    )
    for url in urls:
        try:
            req = urllib.request.Request(
                url + urllib.parse.quote(domain),
                headers={"Accept": "application/dns-json", "User-Agent": UA},
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.load(r)
        except (urllib.error.URLError, OSError, ValueError):
            continue
        if data.get("Status") not in (0, 3):  # 0 = ok, 3 = domínio não existe
            continue
        hosts = []
        for a in data.get("Answer", []):
            if a.get("type") != 15:
                continue
            parts = a.get("data", "").split()
            if len(parts) == 2 and parts[0].isdigit():
                hosts.append((int(parts[0]), parts[1].rstrip(".").lower()))
        return [h for _, h in sorted(hosts)], None
    return None, "DNS não respondeu"


def check_mx(domain, suffixes):
    """Devolve (resultado, texto, servidores)."""
    hosts, err = doh_mx(domain)
    if hosts is None:
        return UNKNOWN, err, []
    if not hosts:
        return REFUSED, "sem registro MX", []
    wrong = [h for h in hosts if not any(h == s or h.endswith("." + s) for s in suffixes)]
    if wrong:
        return REFUSED, "MX fora do provedor esperado", hosts
    return OK, "MX certo", hosts


# ---------- Resend ----------

def resend(method, url, key, payload=None):
    """Chamada à API do Resend. Devolve (dados, erro); o erro nunca leva a chave nem o endereço."""
    time.sleep(API_PAUSE)
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": UA},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r), None
    except urllib.error.HTTPError as e:
        if e.code in (401, 403) and method == "GET":
            return None, NEEDS_FULL_KEY
        detail = ""
        try:
            body = json.loads(e.read().decode("utf-8", "replace") or "{}")
            # Só o nome e a mensagem do erro do Resend (nunca levam a chave nem o endereço).
            detail = ": " + " - ".join(str(body.get(k, "")) for k in ("name", "message") if body.get(k))[:200]
            detail = re.sub(r"[\w.+-]+@[\w.-]+", "<endereço>", detail)
        except Exception:
            pass
        return None, f"Resend respondeu HTTP {e.code}{detail}"
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, f"Resend fora: {type(e).__name__}"


def read_event(event):
    """Traduz o último evento de um envio em (resultado, texto)."""
    if event in DELIVERED:
        return OK, "entregue"
    if event == "bounced":
        return REFUSED, "devolvido"
    if event == "suppressed":
        return REFUSED, "o Resend não envia mais para ela porque já devolveu antes"
    # "failed" é problema do nosso lado do envio (cota, domínio), não da caixa.
    return UNKNOWN, f"sem confirmação de entrega (situação: {event or 'desconhecida'})"


def test_boxes(addresses, key):
    """Manda o teste para cada caixa e espera o desfecho. Devolve {endereço: (resultado, texto)}."""
    out = {}
    pending = {}
    for addr in addresses:
        data, err = resend("POST", RESEND_URL, key, {
            "from": os.environ.get("ALERTA_REMETENTE", "").strip() or SENDER,
            "to": [addr],
            "subject": SUBJECT,
            "text": BODY,
            # Para as respostas automáticas das caixas ignorarem o teste, e para filtrar.
            "headers": {
                "X-Vigia-KTech": "teste-diario",
                "Auto-Submitted": "auto-generated",
                "Precedence": "bulk",
                "X-Auto-Response-Suppress": "All",
            },
            "tags": [{"name": "categoria", "value": "vigia"}],
        })
        if data and data.get("id"):
            pending[addr] = data["id"]
        else:
            out[addr] = (UNKNOWN, "o teste não saiu: " + (err or "o Resend não devolveu o envio"))

    waited = 0
    while pending and waited < POLL_LIMIT:
        pause = FIRST_WAIT if waited == 0 else POLL_WAIT
        time.sleep(pause)
        waited += pause
        for addr, email_id in list(pending.items()):
            data, err = resend("GET", f"{RESEND_URL}/{urllib.parse.quote(str(email_id))}", key)
            if err == NEEDS_FULL_KEY:
                out.update({a: (UNKNOWN, err) for a in pending})
                return out
            out[addr] = (UNKNOWN, err) if err else read_event(data.get("last_event"))
            if out[addr][0] != UNKNOWN:
                del pending[addr]
    return out


# ---------- avisos ----------

def post_json(url, payload, headers=None):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": UA, **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status


def notify(title, message, bad):
    """Avisa pelo ntfy e por e-mail (Resend). Nunca mostra endereço, chave nem tópico na tela."""
    sent = []
    ntfy = os.environ.get("NTFY_URL", "").strip().rstrip("/")
    if ntfy and "/" in ntfy.split("://", 1)[-1]:
        base, topic = ntfy.rsplit("/", 1)
        try:
            post_json(base, {
                "topic": topic,
                "title": title,
                "message": message,
                "priority": 5 if bad else 3,
                "tags": ["rotating_light" if bad else "white_check_mark"],
            })
            sent.append("ntfy")
        except (urllib.error.URLError, OSError) as e:
            print(f"aviso pelo ntfy falhou: {type(e).__name__}")
    key = os.environ.get("RESEND_API_KEY", "").strip()
    to = os.environ.get("ALERTA_EMAIL", "").strip()
    if key and to:
        sender = os.environ.get("ALERTA_REMETENTE", "").strip() or "Status KTech AI <nao-responda@ktechai.com.br>"
        try:
            post_json(
                RESEND_URL,
                {"from": sender, "to": [to], "subject": title, "text": message},
                {"Authorization": "Bearer " + key},
            )
            sent.append("e-mail")
        except urllib.error.HTTPError as e:
            print(f"aviso por e-mail falhou: HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            print(f"aviso por e-mail falhou: {type(e).__name__}")
    print("aviso enviado por: " + (", ".join(sent) if sent else "nenhum canal configurado (NTFY_URL / RESEND_API_KEY + ALERTA_EMAIL)"))


# ---------- rodada ----------

def load_groups(config):
    groups = [dict(g) for g in config["grupos"]]
    raw = os.environ.get("EMAIL_CLIENTES", "").strip()
    if raw:
        try:
            domains = json.loads(raw)
            if not isinstance(domains, list):
                raise ValueError
            groups.append({"id": CLIENT_GROUP, "nome": "E-mail dos clientes", "privado": True, "dominios": domains})
        except ValueError:
            print("EMAIL_CLIENTES não é uma lista JSON válida: grupo de clientes ignorado.")
    return groups


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--resultados", help="arquivo TSV do check.sh, onde entra uma linha por grupo")
    ap.add_argument("--mostrar", action="store_true", help="só mostra; não grava estado nem avisa")
    ap.add_argument("--forcar", action="store_true", help="testa as caixas agora (manda o e-mail de teste)")
    ap.add_argument("--nomes", action="store_true", help="mostra domínios e caixas de clientes na tela")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    now = datetime.now(timezone.utc).replace(microsecond=0)
    config = load_json(CONFIG_FILE, None)
    if not config:
        print("email.json ausente ou inválido.")
        return 1
    groups = load_groups(config)
    state = load_json(STATE_FILE, {})
    prev_groups = state.get("grupos", {})
    key = os.environ.get("RESEND_API_KEY", "").strip()

    boxes_at = state.get("caixas_em")
    age = now - parse_iso(boxes_at) if boxes_at else None
    if args.mostrar:
        boxes_due = args.forcar
    else:
        boxes_due = (
            args.forcar or age is None or age >= EVERY_NORMAL
            or (age >= EVERY_FAILING and any(not g.get("ok", True) for g in prev_groups.values()))
            or any(g["id"] not in prev_groups for g in groups)
        )

    # 1) MX de todos os domínios.
    mx = {}       # (grupo, domínio) -> (resultado, texto, servidores)
    to_test = []  # caixas dos domínios com o MX certo
    for group in groups:
        for d in group["dominios"]:
            domain = d["dominio"].strip().lower()
            res = check_mx(domain, config["provedores"][d["provedor"]])
            mx[(group["id"], domain)] = res
            if res[0] == OK:
                to_test += [f"{b}@{domain}" for b in d.get("caixas") or []]

    # 2) Caixas, quando é hora.
    boxes = {}
    if boxes_due and to_test:
        if key:
            print(f"Testando {len(to_test)} caixa(s) com um e-mail de teste; a confirmação leva alguns minutos.")
            boxes = test_boxes(to_test, key)
        else:
            boxes = {a: (UNKNOWN, "sem RESEND_API_KEY: caixa não testada") for a in to_test}

    # 3) Situação de cada grupo.
    new_groups = {}
    alerts = []
    for group in groups:
        gid = group["id"]
        private = bool(group.get("privado"))
        prev = prev_groups.get(gid, {})
        mx_failures = []   # definitivas, com nomes: só vão para o aviso privado
        box_failures = []
        mx_blind = []      # o que não deu para conferir
        box_blind = []
        boxes_out = []     # detalhe por caixa (só é gravado nos grupos públicos)
        print(f"== {gid}")

        for i, d in enumerate(group["dominios"], 1):
            domain = d["dominio"].strip().lower()
            shown = domain if (not private or args.nomes) else f"cliente {i}"
            res, text, hosts = mx[(gid, domain)]
            print(f"  {shown}: {text}" + (f" ({', '.join(hosts)})" if hosts and not private else ""))
            if res == REFUSED:
                mx_failures.append(f"{domain}: {text}" + (f" ({', '.join(hosts)})" if hosts else ""))
                continue
            if res == UNKNOWN:
                mx_blind.append(f"{domain}: {text}")
                continue
            for j, b in enumerate(d.get("caixas") or [], 1):
                addr = f"{b}@{domain}"
                if addr not in boxes:
                    continue
                r, why = boxes[addr]
                label = addr if (not private or args.nomes) else f"cliente {i}, caixa {j}"
                print(f"    {label}: {r} ({why})")
                if not private:
                    boxes_out.append({"caixa": addr, "resultado": r})
                if r == REFUSED:
                    box_failures.append(f"{addr}: o teste de recebimento voltou ({why})")
                elif r == UNKNOWN:
                    box_blind.append(f"{addr}: {why}")

        # Fora da hora do teste das caixas vale o que o último teste viu.
        boxes_ok = prev.get("caixas_ok", True)
        blind_runs = prev.get("cego", 0)
        if boxes_due:
            if box_failures:
                boxes_ok = False
            elif not box_blind:
                boxes_ok = True
            blind_runs = blind_runs + 1 if (box_blind and not box_failures) else 0

        failures = mx_failures + box_failures
        if not boxes_ok and not box_failures:
            failures.append("caixa devolveu o último teste de recebimento")
        blind = mx_blind + box_blind
        if failures:
            ok = False
        elif mx_blind:
            ok = prev.get("ok", True)  # DNS não respondeu: não muda nada
        else:
            ok = True

        estado = "no ar" if ok else "FORA"
        print(f"  => {estado}" + (f" (sem conseguir conferir: {len(blind)} item(ns))" if blind else ""))

        entry = {
            "ok": ok,
            "desde": prev.get("desde", iso(now)) if prev.get("ok") == ok else iso(now),
            "caixas_ok": boxes_ok,
            "cego": blind_runs,
        }
        if not private:
            entry["caixas"] = boxes_out if boxes_due else prev.get("caixas", [])
        new_groups[gid] = entry

        name = group.get("nome", gid)
        if prev.get("ok", True) and not ok:
            alerts.append((f"E-MAIL FORA: {name}", "\n".join(failures) + "\n\nRunbook: cofre, aprendizados/email-titan-runbook.md", True))
        elif prev.get("ok") is False and ok:
            alerts.append((f"E-mail voltou: {name}", "Todas as caixas e os MX conferidos estão respondendo de novo.", False))
        if boxes_due and blind_runs == BLIND_ALERT:
            alerts.append((
                f"Vigia de e-mail sem enxergar: {name}",
                f"Há {BLIND_ALERT} testes seguidos as caixas ficam sem confirmação.\n" + "\n".join(blind[:10]),
                True,
            ))

    if args.mostrar:
        for title, _, _ in alerts:
            print(f"[aviso que seria enviado] {title}")
        return 0

    for title, message, bad in alerts:
        print(f"aviso: {title}")
        notify(title, message, bad)

    new_state = {"caixas_em": iso(now) if boxes_due else boxes_at, "grupos": new_groups}
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w", encoding="utf-8", newline="\n") as f:
        json.dump(new_state, f, ensure_ascii=False, indent=2)
        f.write("\n")

    if args.resultados:
        with open(args.resultados, "a", encoding="utf-8", newline="\n") as f:
            for gid, g in new_groups.items():
                f.write(f"{gid}\t{'200' if g['ok'] else '550'}\t0\n")

    out = os.environ.get("GITHUB_OUTPUT")
    if out and boxes_due:
        with open(out, "a", encoding="utf-8") as f:
            f.write("email_checked=true\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
