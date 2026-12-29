"""Vigia de e-mail: confere se os domínios ainda recebem e-mail e se cada caixa conhecida existe.

Duas checagens, nenhuma manda e-mail:

1. MX (a cada rodada): o MX de cada domínio precisa apontar para o provedor esperado.
   Consulta por DNS sobre HTTPS (Cloudflare, com o Google de reserva).
2. Caixa: pergunta ao servidor de e-mail se ele aceita o destinatário, sem entregar nada.
   a) Direto: conversa SMTP com o MX até o RCPT TO e encerra, sem DATA. 250 = a caixa existe;
      5xx = recusada (apagada/suspensa). Um endereço que não existe é testado junto, como
      controle: se o servidor aceitar até ele, o resultado do domínio fica "indefinido".
      Uma vez por hora; a cada rodada enquanto houver falha.
   b) Pelo verificador: nos runners do GitHub a porta 25 ora sai, ora não, e quando sai o Titan
      recusa a consulta porque o runner não tem DNS reverso (550 5.7.25). Quando o teste direto
      não dá resposta e existe a chave QEV_API_KEY, a mesma pergunta é feita pela API do
      QuickEmailVerification, que faz o RCPT TO a partir dos servidores deles.
      A cada 3 horas (cota grátis diária); a cada 30 minutos enquanto houver falha.

Resultado por grupo ("email-ktech", "email-clientes"):
  - fora do ar: MX errado/ausente ou alguma caixa recusada (confirmada numa segunda tentativa);
  - no ar: tudo conferido;
  - indefinido (porta 25 fechada e sem verificador, 4xx, DNS fora): mantém o estado anterior e
    conta a rodada como "cega"; na terceira seguida avisa que o vigia não está enxergando.

Os domínios e caixas da KTech ficam em email.json. Os de clientes vêm do segredo EMAIL_CLIENTES
(mesmo formato da lista "dominios") e nunca aparecem na tela, no data/email.json nem na página.

Uso:
  python scripts/check_email.py --resultados <tsv>   # rodada normal (chamada pelo check.sh)
  python scripts/check_email.py --mostrar            # só mostra; não grava nem avisa
  opções: --forcar (testa as caixas mesmo fora da hora), --nomes (mostra os nomes dos clientes)

Variáveis: EMAIL_CLIENTES, QEV_API_KEY, NTFY_URL, RESEND_API_KEY, ALERTA_EMAIL, ALERTA_REMETENTE.
"""

import argparse
import json
import os
import re
import secrets
import smtplib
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
# Intervalo do teste das caixas, por modo: (normal, enquanto houver falha). 55 e não 60: o cron atrasa.
EVERY = {
    "smtp": (timedelta(minutes=55), timedelta(0)),
    "api": (timedelta(minutes=175), timedelta(minutes=25)),
}
SMTP_TIMEOUT = 10
SMTP_PORT = 25
RETRY_WAIT = 20
BLIND_ALERT = 3
CLIENT_GROUP = "email-clientes"
QEV_URL = "https://api.quickemailverification.com/v1/verify"

OK, REFUSED, UNKNOWN = "aceita", "recusa", "indefinido"
NO_PORT_25 = "sem saída pela porta 25"

# Vira True na primeira conexão que não sai: daí em diante a rodada não tenta mais o SMTP direto.
port25_closed = False
used_api = False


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


# ---------- caixas: SMTP direto ----------

def read_rcpt(code, msg):
    """Classifica a resposta do RCPT TO: "ok", "sem_caixa", "sem_dominio", "politica" ou "temporario"."""
    if code in (250, 251):
        return "ok"
    if not 500 <= code < 600:
        return "temporario"
    text = msg.decode("utf-8", "replace").lower() if isinstance(msg, bytes) else str(msg).lower()
    if "relay" in text:
        return "sem_dominio"  # o servidor do MX não hospeda (mais) este domínio
    enhanced = re.search(r"\b5\.(\d+)\.\d+\b", text)
    if enhanced:
        # 5.1.x endereço inexistente, 5.2.x caixa desativada/cheia; o resto (5.7.x...) é bloqueio a quem pergunta.
        return "sem_caixa" if enhanced.group(1) in ("1", "2") else "politica"
    gone = ("unknown", "not found", "does not exist", "doesn't exist", "no such", "unavailable", "disabled", "suspended", "invalid")
    return "sem_caixa" if any(g in text for g in gone) else "politica"


def reply_text(code, msg, addr):
    """Resposta do servidor para mostrar no log, sem o endereço nem o domínio consultado."""
    text = msg.decode("utf-8", "replace") if isinstance(msg, bytes) else str(msg)
    text = re.sub(r"<[^>]*>", "<...>", " ".join(text.split()))
    for part in (addr, addr.split("@", 1)[1]):
        text = re.sub(re.escape(part), "...", text, flags=re.IGNORECASE)
    return f"{code} {text[:90]}".strip()


def smtp_probe(mx_hosts, helo, mail_from, addresses):
    """Pergunta ao MX se aceita cada endereço. Devolve ({endereço: (classe, resposta)}, erro)."""
    global port25_closed
    if port25_closed:
        return None, NO_PORT_25
    last_error = "sem servidor MX"
    for host in mx_hosts:
        smtp = None
        try:
            smtp = smtplib.SMTP(timeout=SMTP_TIMEOUT, local_hostname=helo)
            smtp._host = host  # o starttls usa este nome
            try:
                code, _ = smtp.connect(host, SMTP_PORT)
            except OSError:
                port25_closed = True
                return None, NO_PORT_25
            if code != 220:
                last_error = f"MX respondeu {code} na conexão"
                continue
            smtp.ehlo()
            if smtp.has_extn("starttls"):
                smtp.starttls()
                smtp.ehlo()
            code, _ = smtp.mail(mail_from)
            if code != 250:
                last_error = f"MX respondeu {code} ao remetente de teste"
                continue
            out = {}
            for addr in addresses:
                code, msg = smtp.rcpt(addr)
                out[addr] = (read_rcpt(code, msg), reply_text(code, msg, addr))
            try:
                smtp.rset()
            except (smtplib.SMTPException, OSError):
                pass
            return out, None
        except Exception as e:  # nada daqui pode derrubar a rodada: vira "indefinido"
            last_error = f"conversa SMTP interrompida: {type(e).__name__}"
        finally:
            if smtp is not None:
                try:
                    smtp.quit()
                except Exception:
                    pass
    return None, last_error


# ---------- caixas: verificador (quando a porta 25 não sai) ----------

def read_api_answer(data):
    """Traduz a resposta do QuickEmailVerification em (resultado, texto)."""
    if str(data.get("success")).lower() != "true":
        return UNKNOWN, "verificador não respondeu a consulta"
    reason = str(data.get("reason", ""))
    if str(data.get("accept_all")).lower() == "true":
        return UNKNOWN, "o servidor aceita qualquer endereço; não dá para conferir"
    if data.get("result") == "valid":
        return OK, "verificador: aceita"
    if data.get("result") == "invalid" and reason in ("rejected_email", "invalid_domain", "no_mx_record"):
        return REFUSED, f"verificador: {reason}"
    return UNKNOWN, f"verificador: {data.get('result', 'sem resultado')} ({reason or 'sem motivo'})"


def api_probe(address, key):
    global used_api
    used_api = True
    url = QEV_URL + "?" + urllib.parse.urlencode({"email": address, "apikey": key})
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=40) as r:
            return read_api_answer(json.load(r))
    except urllib.error.HTTPError as e:
        # Nunca mostrar a URL: ela leva a chave.
        return UNKNOWN, f"verificador respondeu HTTP {e.code}"
    except (urllib.error.URLError, OSError, ValueError) as e:
        return UNKNOWN, f"verificador fora: {type(e).__name__}"


def check_boxes(addresses, mx_hosts, helo, mail_from):
    """Devolve lista de (endereço, resultado, texto)."""
    domain = addresses[0].split("@", 1)[1]
    # Controle: um endereço que não existe. Só vale o resultado do domínio se o servidor
    # recusar o controle por "caixa inexistente"; assim um bloqueio a quem pergunta não vira alarme.
    control = f"vigia-nao-existe-{secrets.token_hex(4)}@{domain}"
    answers, err = smtp_probe(mx_hosts, helo, mail_from, addresses + [control])
    if answers is not None:
        kind, reply = answers[control]
        if kind == "ok":
            return [(a, UNKNOWN, "o servidor aceita qualquer endereço; não dá para conferir") for a in addresses]
        if kind == "sem_dominio":
            return [(a, REFUSED, f"o servidor do MX não reconhece mais o domínio: {reply}") for a in addresses]
        if kind == "sem_caixa":
            result = {"ok": OK, "sem_caixa": REFUSED, "sem_dominio": REFUSED}
            return [(a, result.get(answers[a][0], UNKNOWN), answers[a][1]) for a in addresses]
        # O servidor recusou quem pergunta (o Titan exige DNS reverso, que o runner não tem).
        err = f"o servidor recusou a consulta em si; controle: {reply}"
    key = os.environ.get("QEV_API_KEY", "").strip()
    if not key:
        return [(a, UNKNOWN, err) for a in addresses]
    return [(a, *api_probe(a, key)) for a in addresses]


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
                "https://api.resend.com/emails",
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
    ap.add_argument("--forcar", action="store_true", help="testa as caixas mesmo fora da hora")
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

    boxes_at = state.get("caixas_em")
    normal, failing = EVERY.get(state.get("modo"), EVERY["smtp"])
    age = now - parse_iso(boxes_at) if boxes_at else None
    boxes_due = (
        args.forcar or args.mostrar or age is None
        or age >= normal
        or (age >= failing and any(not g.get("ok", True) for g in prev_groups.values()))
        or any(g["id"] not in prev_groups for g in groups)
    )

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
            suffixes = config["provedores"][d["provedor"]]
            res, text, hosts = check_mx(domain, suffixes)
            print(f"  {shown}: {text}" + (f" ({', '.join(hosts)})" if hosts and not private else ""))
            if res == REFUSED:
                mx_failures.append(f"{domain}: {text}" + (f" ({', '.join(hosts)})" if hosts else ""))
                continue
            if res == UNKNOWN:
                mx_blind.append(f"{domain}: {text}")
                continue
            addresses = [f"{b}@{domain}" for b in d.get("caixas") or []]
            if not addresses or not boxes_due:
                continue
            results = check_boxes(addresses, hosts, config["helo"], config["mail_from"])
            refused = [a for a, r, _ in results if r == REFUSED]
            if refused:
                # Segunda tentativa, só das recusadas, antes de dar a caixa como perdida.
                time.sleep(RETRY_WAIT)
                again = {a: (r, why) for a, r, why in check_boxes(refused, hosts, config["helo"], config["mail_from"])}
                results = [(a, *again[a]) if a in again else (a, r, why) for a, r, why in results]
            for j, (addr, r, why) in enumerate(results, 1):
                label = addr if (not private or args.nomes) else f"cliente {i}, caixa {j}"
                print(f"    {label}: {r} ({why})")
                if not private:
                    boxes_out.append({"caixa": addr, "resultado": r})
                if r == REFUSED:
                    box_failures.append(f"{addr}: caixa recusada pelo servidor ({why})")
                elif r == UNKNOWN:
                    box_blind.append(f"{addr}: {why}")

        # Fora da hora do teste das caixas vale o que a última rodada completa viu.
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
            failures.append("caixa recusada na última conferência completa")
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
                f"Há {BLIND_ALERT} rodadas o teste das caixas não consegue uma resposta.\n" + "\n".join(blind[:10]),
                True,
            ))

    if args.mostrar:
        for title, _, _ in alerts:
            print(f"[aviso que seria enviado] {title}")
        return 0

    for title, message, bad in alerts:
        print(f"aviso: {title}")
        notify(title, message, bad)

    new_state = {
        "caixas_em": iso(now) if boxes_due else boxes_at,
        "modo": ("api" if used_api else "smtp") if boxes_due else state.get("modo", "smtp"),
        "grupos": new_groups,
    }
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
