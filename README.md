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
aparece na página, no `data/` nem no log).

- **MX, a cada rodada (5 min):** o MX de cada domínio precisa apontar para o provedor esperado
  (`provedores` em `email.json`). MX ausente ou trocado derruba o serviço na hora.
- **Caixas, uma vez por dia:** o vigia manda pelo Resend um e-mail curto de teste para cada caixa
  (remetente `nao-responda@ktechai.com.br`, assunto `[vigia-ktech] teste diario de recebimento`,
  cabeçalho `X-Vigia-KTech: teste-diario`) e, de 1 a 5 minutos depois, pergunta à API do Resend
  o que aconteceu com cada envio (`GET /emails/{id}`, campo `last_event`):
  - `delivered` = a caixa existe;
  - `bounced` (ou `suppressed`) = a caixa sumiu: o serviço cai e o aviso sai;
  - qualquer outra situação (ainda sem confirmação, `failed`, sem chave) = "indefinido": não
    derruba o serviço; no terceiro teste seguido assim, o vigia avisa que não está enxergando.
  - Enquanto houver caixa recusada, o teste se repete a cada 3 horas. Para testar na hora:
    Actions > Checagem > Run workflow, com a opção de testar as caixas marcada.
- **Por que um e-mail de verdade:** perguntar direto ao servidor (SMTP até o `RCPT TO`, sem
  enviar nada) não funciona a partir do GitHub. A porta 25 ora não sai do runner, e quando sai o
  Titan recusa quem não tem DNS reverso (`550 5.7.25 Cannot find your hostname`). Testado em
  29/12/2026. Serviço externo de verificação foi descartado para não mandar endereços a terceiros.
- **Aviso** quando um grupo cai ou volta: ntfy (`NTFY_URL`) e e-mail pelo Resend para
  `ALERTA_EMAIL`, que não dependem das caixas vigiadas.

Segredos do repositório (Settings > Secrets and variables > Actions):

| Segredo | Conteúdo |
|---|---|
| `EMAIL_CLIENTES` | lista JSON de clientes, no formato de `dominios` do `email.json`: `[{"dominio":"exemplo.com.br","provedor":"titan","caixas":["contato"]}]` (sem `caixas`, confere só o MX) |
| `RESEND_API_KEY` | chave do Resend com permissão **Full access**. A chave "Sending access" manda o teste mas não consegue consultar o resultado, e o Resend não tem um escopo intermediário só de leitura |
| `NTFY_URL` | endereço completo do tópico do ntfy (`https://ntfy.sh/<tópico>`) |
| `ALERTA_EMAIL` | endereço que recebe o aviso (fora dos domínios vigiados) |

Cuidados:

- Depois de uma devolução, o Resend põe o endereço na lista de supressão e para de enviar para
  ele. Quando a caixa for recriada, tire o endereço de lá (painel do Resend > Suppressions);
  senão o vigia continua marcando a caixa como fora.
- Cada caixa recebe um e-mail por dia. Crie nela um filtro pelo assunto `[vigia-ktech]` (mover
  para a pasta "Vigia" e marcar como lida); o texto do filtro está no runbook.
- `python scripts/check_email.py --mostrar` mostra só o MX e não envia nada (é o que o workflow
  `Teste` roda em todo PR). `--nomes` mostra também os clientes; só no PC.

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
