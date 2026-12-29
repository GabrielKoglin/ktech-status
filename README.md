# Status da KTech AI

Página pública de status dos sistemas da KTech AI, em https://status.ktechai.com.br.

Roda inteira no GitHub (Actions + Pages), fora do servidor da empresa: se o servidor cair, a
página continua no ar e mostra a queda. Não usa token pessoal, só o `GITHUB_TOKEN` padrão do
Actions.

## Como funciona

- `.github/workflows/check.yml` roda a cada 5 minutos (e à mão, em "Run workflow").
- `scripts/check.sh` testa cada serviço de `services.json` com `curl` (timeout de 10 s, 2
  tentativas antes de marcar fora; no ar = HTTP 200) e chama `scripts/update_data.py`.
- `data/status.json` guarda a situação atual; `data/history.json` guarda, por serviço e por dia
  (UTC), os segundos no ar e fora do ar dos últimos 90 dias.
- O commit em `data/` só acontece quando algum serviço muda de estado ou uma vez por hora, para
  não encher o histórico. O site é publicado no Pages a cada rodada, então a página fica sempre
  com a última checagem.
- `site/` é a página (HTML, CSS e JS puros, sem dependências), em português, inglês e espanhol
  pelo idioma do navegador, com seletor.

O cron do GitHub pode atrasar alguns minutos (às vezes mais em horário de pico). É normal. A
página avisa quando a última checagem tem mais de 30 minutos.

## Adicionar um serviço

Acrescente um item em `services.json`:

```json
{
  "id": "novo-servico",
  "name": { "pt": "Novo serviço", "en": "New service", "es": "Nuevo servicio" },
  "url": "https://exemplo.ktechai.com.br/health"
}
```

- `id`: curto, sem espaço, não muda depois (é a chave do histórico).
- `url`: um endereço que responde 200 sem login nem redirecionamento.

Para testar localmente: `bash scripts/check.sh` (precisa de `curl` e Python 3) e depois
`python -m http.server` dentro de uma pasta com `site/` + `data/` copiados.

## Vigia de e-mail

`scripts/check_email.py` roda dentro do `check.sh` e alimenta dois serviços da página:
**E-mail KTech** e **E-mail dos clientes** (agregado: nenhum domínio ou endereço de cliente
aparece na página, no `data/` nem no log). Nenhuma das checagens manda e-mail.

- **MX, a cada rodada:** o MX de cada domínio precisa apontar para o provedor esperado
  (`provedores` em `email.json`). MX ausente ou trocado derruba o serviço na hora.
- **Caixas:** pergunta ao servidor de e-mail se ele aceita cada destinatário (conversa SMTP até o
  `RCPT TO`, sem `DATA`). Aceita = existe; recusa (5xx) = apagada ou suspensa, confirmada numa
  segunda tentativa.
  - Direto na porta 25, uma vez por hora. Funciona no runner do GitHub para o `notin.com.br`
    (Cloudflare), quando o runner da vez consegue sair pela porta 25.
  - **Para o Titan o teste direto não funciona no runner** (testado em 29/12/2026): ou a porta 25
    não sai, ou o Titan recusa a consulta porque o runner não tem DNS reverso (`550 5.7.25
    Cannot find your hostname`). O PC, o servidor koglin e a VPS da Hostinger não saem pela
    porta 25. Por isso, no Actions, a pergunta é feita pela API do QuickEmailVerification
    (segredo `QEV_API_KEY`), a cada 3 horas por causa da cota grátis; a cada 30 minutos enquanto
    houver falha. **Sem a chave, as caixas do Titan ficam "indefinido": só o MX é vigiado**, e
    depois de 3 rodadas o vigia avisa que não está enxergando.
- Resposta indefinida nunca derruba o serviço (não gera falso alarme).
- **Aviso** quando um grupo cai ou volta: ntfy (`NTFY_URL`) e e-mail pelo Resend
  (`RESEND_API_KEY` + `ALERTA_EMAIL`), que não dependem das caixas vigiadas.

Segredos do repositório (Settings > Secrets and variables > Actions):

| Segredo | Conteúdo |
|---|---|
| `EMAIL_CLIENTES` | lista JSON de clientes, no formato de `dominios` do `email.json`: `[{"dominio":"exemplo.com.br","provedor":"titan","caixas":["contato"]}]` (sem `caixas`, confere só o MX) |
| `QEV_API_KEY` | chave da API do QuickEmailVerification |
| `NTFY_URL` | endereço completo do tópico do ntfy (`https://ntfy.sh/<tópico>`) |
| `RESEND_API_KEY` | chave do Resend com permissão só de envio |
| `ALERTA_EMAIL` | endereço que recebe o aviso (fora do domínio vigiado) |

Para ver o resultado por caixa sem gravar nem avisar: `python scripts/check_email.py --mostrar`
(`--nomes` mostra também os clientes; só no PC). O workflow `Teste` faz isso em todo PR.
Caixa nova da KTech: acrescente em `email.json`. O que fazer quando o aviso chegar: runbook no
cofre, `aprendizados/email-titan-runbook.md`.

## Passos que faltam (uma vez)

1. Criar o repositório **público** `GabrielKoglin/ktech-status` e enviar este conteúdo.
2. Em Settings > Pages, em "Build and deployment", escolher **Source: GitHub Actions**.
3. Em Settings > Actions > General, conferir que os workflows podem rodar. As permissões de
   escrita já estão no próprio workflow.
4. Rodar o workflow "Checagem" uma vez à mão (Actions > Checagem > Run workflow).
5. No Cloudflare (zona ktechai.com.br): registro **CNAME** `status` apontando para
   `gabrielkoglin.github.io`, com o proxy **desligado** (nuvem cinza, "DNS only") no início.
6. Em Settings > Pages, preencher o domínio personalizado `status.ktechai.com.br` (o arquivo
   `site/CNAME` já tem o nome) e esperar a verificação do DNS.
7. Quando o certificado sair, marcar **Enforce HTTPS**. Depois disso, se quiser, dá para ligar
   o proxy do Cloudflare (com SSL em "Full").

## Observações

- Repositório público: nada de segredo aqui. As URLs testadas são as públicas de cada sistema.
- O workflow de agendamento é desativado pelo GitHub depois de 60 dias sem atividade no
  repositório. Os commits horários de `data/` devem evitar isso; se acontecer, reative em
  Actions > Checagem > Enable workflow.
