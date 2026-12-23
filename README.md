# Sonora

[English version](README.en.md)

Trabalho de Conclusão de Curso em Sistemas de Informação (PUCRS), de Lorenzo
Schavinski Eulalio de Souza, orientado por Michael da Costa Móra. A monografia
está em [`monografia/monografia.pdf`](monografia/monografia.pdf), com o
código-fonte LaTeX em `monografia/`.

Sistema de recomendação musical conversacional. O usuário descreve seu gosto em
linguagem natural ou importa uma playlist pública (Spotify, YouTube Music ou
Deezer); o Sonora gera um perfil de gosto persistente e, a cada mensagem do chat,
responde com faixas verificadas em catálogos reais e ranqueadas de acordo com esse perfil.

O sistema usa a Geração Aumentada por Recuperação (RAG) de duas formas:

- **RAG padrão, ao importar uma playlist:** cada faixa é enriquecida com metadados do
  MusicBrainz, do Deezer, do Last.fm e do Discogs, e só então a LLM escreve o perfil
  de gosto com base nesses dados.
- **Variante de RAG, ao propor músicas:** a LLM recebe contexto buscado em fontes
  musicais, propõe as faixas, e cada uma é verificada nos catálogos antes de aparecer.

Backend em FastAPI com SQLAlchemy assíncrono sobre SQLite. O cliente é o app
Flutter em `mobile/`.

## Status

Projeto concluído. O servidor usado durante o trabalho foi desligado; para usar o
sistema, rode o backend localmente e aponte o app para ele.

## Como funciona

1. **Perfil** — a partir do texto livre ou das faixas da playlist importada, uma
   LLM produz um perfil estruturado (texto do perfil, resumo exibido ao usuário e
   características de gosto).
2. **Planejamento** — cada mensagem passa pelo Planejador (`PLANNER`), que decide a ação
   (`recommend`, `ask_followup`, `update_profile`, `chitchat`) e extrai a intenção
   do turno; em seguida um construtor determinístico resolve as restrições
   (artistas e gêneros pedidos ou excluídos, país, novidade).
3. **Proposta e verificação** — uma LLM, o Proponente (`PROPOSER`), propõe
   faixas a partir da intenção e do perfil, e cada proposta é verificada nos
   catálogos configurados (`CATALOG_PROVIDERS`: Deezer, iTunes, YouTube Music,
   Spotify). Nada que não tenha sido encontrado em um catálogo real chega ao
   usuário. Turnos do tipo "mais desse artista" pulam o Proponente e amostram a
   discografia do artista.
4. **Enriquecimento** — as candidatas verificadas recebem gêneros, tags, data de
   lançamento e afins pela cascata MusicBrainz → Last.fm → Deezer → Discogs.
5. **Filtros e ranqueamento** — faixas já vistas e as bloqueadas pelas restrições
   são descartadas; o restante é ordenado por um ranqueador sensível à intenção.
6. **Resposta** — uma LLM, o Redator (`RESPONDER`), escreve a resposta final com uma justificativa por faixa,
   validada deterministicamente antes de ser entregue.

## Requisitos

- Python >= 3.11
- [uv](https://docs.astral.sh/uv/)
- Docker, apenas se for rodar o banco local do MusicBrainz
- Flutter, para o app (ver `mobile/README.md`)

## Configuração

Copie `.env.example` para `.env` na raiz do repositório. Esse arquivo é a
referência das variáveis disponíveis.

### Papéis de LLM

Cada um dos quatro papéis (`PLANNER`, `PROPOSER`, `PROFILE`, `RESPONDER`) usa
`<PAPEL>_PROVIDER` e `<PAPEL>_MODEL`. Os provedores aceitos são `gemini`, `groq`
e `vercel`. O `.env.example` já traz a configuração usada no trabalho; basta
preencher as chaves. Essa configuração:

- Planejador: `vercel` com `google/gemini-2.5-flash-lite`;
- Proponente, geração do perfil (`PROFILE`) e Redator: `gemini` com `gemini-3.8-flash`;
- fallback de todos os papéis: `groq` com `openai/gpt-oss-120b`.

Para essa configuração, preencha as três chaves:

- `AI_GATEWAY_API_KEY` (Vercel AI Gateway);
- `GOOGLE_AI_STUDIO_API_KEY` (Gemini);
- `GROQ_API_KEY` (Groq).

### Opcionais

- `LASTFM_API_KEY` e `DISCOGS_TOKEN`: enriquecimento complementar.
- `DEEPL_API_KEY`: traduz o resumo do perfil para pt-BR; sem ela, o resumo fica
  em inglês.
- `SPOTIFY_CLIENT_ID` e `SPOTIFY_CLIENT_SECRET`: busca no Spotify. Depois de
  preenchê-las, adicione `spotify` a `CATALOG_PROVIDERS`.

### MusicBrainz

Opcional. Exige um banco local do MusicBrainz
([musicbrainz-docker](https://github.com/metabrainz/musicbrainz-docker)),
`MUSICBRAINZ_DB_URL` apontando para ele e o schema `app_search`, criado a partir
da raiz do repositório:

```powershell
uv run python backend/scripts/build_mb_search_index.py
```

O stack do musicbrainz-docker precisa estar no ar, com o banco já importado (o README dele explica a importação).
Por padrão, o stack não expõe o Postgres ao host. Para publicar a porta 5432, rode no clone do musicbrainz-docker `admin/configure add publishing-db-port` e depois `docker compose up -d`.
A construção do schema leva cerca de 20 minutos.

O pedido "mais desse artista" amostra a discografia do artista no MusicBrainz.
Para artistas fora dele, ou sem o MusicBrainz, a lista vem do Last.fm (requer
`LASTFM_API_KEY`) e, se ele não trouxer faixas, do Deezer. O sistema funciona
sem o MusicBrainz; para não tentar a conexão, defina `MUSICBRAINZ_ENABLED=false`.

`GET /health` mostra o estado do backend.

## Como rodar

Rode os comandos a partir da raiz do repositório, onde fica o `.env`.

```powershell
uv sync
uv run python backend/alembic/migrate.py
uv run uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8765
```

A migração é obrigatória; o backend não sobe com o schema desatualizado.

A aplicação sobe em `http://localhost:8765`, a porta que o app usa. A lista completa de rotas, com os campos de cada uma, fica em `http://localhost:8765/docs` com o backend no ar.

### Primeiro uso da API

1. `POST /api/auth/register` com `{"email": "...", "password": "..."}` (senha
   com no mínimo 8 caracteres). Retorna `{"user_id": "..."}`.
2. `POST /api/auth/login` com o mesmo corpo. Retorna `{"token": "..."}`. Envie
   `Authorization: Bearer <token>` em todas as chamadas seguintes.
3. `POST /api/profile/generate-from-text` com `{"description": "...",
   "language": "pt-BR"}`. Retorna 202 com `{"job_id": "..."}`. Consulte
   `GET /api/profile/jobs/{job_id}` até `status` virar `succeeded`.
4. `POST /api/conversations`, sem corpo. Retorna `{"id": ...}`.
5. `POST /api/recommendations` com `{"conversation_id": <id>, "message": "..."}`.

## Testes

```powershell
uv run pytest
```

## Limitações conhecidas

- As URLs de prévia de áudio gravadas expiram, e nada as renova.
- O app versionado aponta para o IP do servidor antigo; ver `mobile/README.md`
  para trocá-lo antes de compilar.
- As páginas HTML em `backend/app/templates/` são um protótipo descontinuado da
  primeira fase do trabalho. Elas não têm login e não funcionam com a API atual.

## Licença

MIT. Ver `LICENSE`.
