# Sonora

Sistema de recomendação musical conversacional. O usuário descreve seu gosto em
linguagem natural ou importa uma playlist pública (Spotify, YouTube Music ou
Deezer); o Sonora gera um perfil de gosto persistente e, a cada mensagem do chat,
responde com faixas verificadas em catálogos reais e ranqueadas contra esse perfil.

Backend em FastAPI com SQLAlchemy assíncrono sobre SQLite (Postgres também
funciona via `DATABASE_URL`), servindo também as páginas HTML da interface.

## Como funciona

1. **Perfil** — a partir do texto livre ou das faixas da playlist importada, um
   LLM produz um perfil estruturado (texto do perfil, resumo exibido ao usuário e
   características de gosto).
2. **Planejamento** — cada mensagem passa por um planner que decide a ação
   (`recommend`, `ask_followup`, `update_profile`, `chitchat`) e extrai a intenção
   do turno; em seguida um construtor determinístico resolve as restrições
   (artistas e gêneros pedidos ou excluídos, país, novidade).
3. **Proposta e verificação** — um LLM propõe faixas a partir da intenção e do
   perfil, e cada proposta é verificada nos catálogos configurados
   (`CATALOG_PROVIDERS`: Deezer, iTunes, YouTube Music, Spotify). Nada que não
   tenha sido encontrado em um catálogo real chega ao usuário. Turnos do tipo
   "mais desse artista" pulam o LLM e amostram a discografia direto do
   MusicBrainz.
4. **Enriquecimento** — as candidatas verificadas recebem gêneros, tags, data de
   lançamento e afins pela cascata MusicBrainz → Last.fm → Deezer → Discogs, com
   cache em banco.
5. **Filtros e ranqueamento** — faixas já vistas e as bloqueadas pelas restrições
   são descartadas; o restante é ordenado por um ranqueador sensível à intenção.
6. **Resposta** — um LLM escreve a resposta final com uma justificativa por faixa,
   validada deterministicamente antes de ser entregue. A gravação da conversa e
   das recomendações acontece por uma fila de persistência fora do caminho da
   resposta.

Esse é o único caminho de recomendação: toda requisição precisa carregar uma
mensagem de texto. Mensagem ausente ou em branco é erro do cliente (HTTP 422),
não um pedido de recomendação "baseada no perfil".

## Requisitos

- Python >= 3.11
- [uv](https://docs.astral.sh/uv/)
- Docker, apenas se for rodar o stack local do MusicBrainz

## Configuração

Copie `.env.example` para `.env` e preencha o que for usar — esse arquivo é a
referência das variáveis disponíveis, com comentários explicando cada bloco.

O mínimo para subir:

- **Papéis de LLM.** Os quatro papéis (`PLANNER`, `PROPOSER`, `PROFILE`,
  `RESPONDER`) exigem `<PAPEL>_PROVIDER` e `<PAPEL>_MODEL` preenchidos; se um dos
  dois faltar, o startup aborta. `PLANNER_MODEL` vem vazio no `.env.example` e
  precisa ser escolhido.
- **Chave do provedor.** Provedores registrados e a chave que cada um lê:
  `gemini` → `GOOGLE_AI_STUDIO_API_KEY`, `groq` → `GROQ_API_KEY`, `vercel`
  (AI Gateway) → `AI_GATEWAY_API_KEY`. Só é exigida a chave dos provedores que os
  papéis configurados de fato usam.

Opcionais, cada um degrada apenas o que depende dele: `MUSICBRAINZ_DB_URL` (mais o
stack `musicbrainz-docker`, fonte primária de metadados), `LASTFM_API_KEY` e
`DISCOGS_TOKEN` (enriquecimento complementar), `SPOTIFY_CLIENT_ID` e
`SPOTIFY_CLIENT_SECRET` (busca no catálogo do Spotify).

`GET /health` mostra o provedor e o modelo resolvidos por papel, o estado do
schema, do pool do MusicBrainz e da fila de persistência.

## Como rodar

Sempre a partir da raiz do repositório: `config.py` resolve `env_file=".env"`
relativo ao diretório de trabalho, e o `.env` fica na raiz — rodar de dentro de
`backend/` perde silenciosamente as credenciais.

```powershell
uv sync
uv run python backend/alembic/migrate.py
uv run uvicorn app.main:app --reload --app-dir backend
```

A migração é obrigatória: o startup não cria nem migra tabelas, apenas verifica se
o schema está no head atual (`backend/app/database.py`, `SCHEMA_HEAD`) e recusa
subir se não estiver. O banco de desenvolvimento é descartável — em vez de migrar
para trás, apague `backend/sonora.db` e rode a migração de novo.

A aplicação sobe em `http://localhost:8000`:

- `GET /` — chat; a própria página redireciona para `/generate` se a conta ainda não tem perfil
- `GET /generate` — geração de perfil por texto ou importação de playlist
- `GET /profile` — visualização e edição do perfil
- `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me`
- `POST /api/profile/generate-from-text`
- `POST /api/profile/generate-from-playlist`
- `GET /api/profile/jobs/{job_id}` — progresso e resultado da geração
- `GET /api/profile/me`, `POST /api/profile/edit`, `POST /api/profile/confirm`
- `POST /api/recommendations` — recomendações ranqueadas; exige `message` não vazio
- `POST /api/feedback` — veredito (positivo/negativo) sobre uma faixa recomendada
- `POST /api/conversations`, `GET /api/conversations`, `GET /api/conversations/{id}`

A conta é criada e autenticada por `/api/auth` (email e senha, token bearer);
as rotas exigem esse token. O cliente web (`chat.html`) e o cliente Flutter
(`mobile/`, ver `mobile/README.md`) consomem essa mesma API.

## Testes

```powershell
uv run pytest
```

Os testes ficam em `backend/tests/`, agrupados por área (`app/`, `catalog/`,
`llm/`, `persistence/`, `pipeline/`, `measurement/`).
