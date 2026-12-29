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
