# Sonora

Sistema de recomendação musical conversacional. O usuário descreve seu gosto musical em linguagem natural (texto livre ou importando uma playlist do Spotify/YouTube Music), e o Sonora gera um perfil de gosto persistente e recomenda faixas verificadas em catálogos reais, ranqueadas contra esse perfil.

## Como funciona

1. **Geração de perfil** — a partir de uma descrição textual ou de uma playlist importada, um modelo de linguagem interpreta o gosto musical do usuário e produz um perfil estruturado (gêneros, características, assinatura de gosto).
2. **Planejamento de intenção** — cada mensagem do chat passa por um planejador (LLM) que extrai a ação e as flags de intenção (artista/gênero/país desejado, exclusões, novidade, etc.).
3. **Proposta e verificação** — um segundo LLM propõe faixas com base na intenção e no perfil; cada proposta é verificada deterministicamente contra os catálogos reais (nada não-verificado chega ao usuário).
4. **Enriquecimento de metadados** — cada candidata verificada é enriquecida com gêneros, tags, data de lançamento e outros metadados vindos de MusicBrainz (fonte primária, banco Postgres auto-hospedado), com Last.fm, Deezer e Discogs como fontes complementares.
5. **Filtros e ranqueamento** — filtros determinísticos (artista/gênero/país excluído, já visto) e um ranqueador sensível à intenção selecionam e ordenam as faixas.
6. **Resposta** — um terceiro LLM escreve a resposta final com justificativas por faixa, validada deterministicamente antes de chegar ao usuário via chat.

Mensagens sem texto (recomendação simples "baseada no perfil") usam um caminho legado mais simples (geração de query → busca → ranqueamento por perfil), mantido em paralelo ao fluxo acima.

Construído com FastAPI, SQLAlchemy (async) e SQLite/Postgres.

## Requisitos

- Python >= 3.11
- [uv](https://docs.astral.sh/uv/) para gerenciamento de dependências
- Docker (opcional, apenas se for rodar o stack local do MusicBrainz)

## Configuração

Copie `.env.example` para `.env` e preencha as variáveis relevantes:

**LLM — fluxo principal (obrigatório para qualquer mensagem com texto)**
- `GROQ_API_KEY` — planejador de intenção (`llama-3.3-70b-versatile`)
- `GOOGLE_AI_STUDIO_API_KEY` — geração de perfil, proposta e resposta final (`gemini-flash-latest`); tier gratuito é 5 RPM / 20 RPD
- `GET /health` mostra o provedor/modelo resolvido por papel — útil para confirmar as chaves antes de testar

**LLM — fluxo legado (recomendação sem mensagem de texto; pelo menos um provedor abaixo)**
- `SAMBANOVA_API_KEY_1` / `_2` / `_3` — chain de fallback, `_3` tem prioridade mais alta
- `SAMBANOVA_MODEL`, `SAMBANOVA_PROFILE_MODEL`, `SAMBANOVA_REASONING_EFFORT`
- `NVIDIA_API_KEY`, `NVIDIA_MODEL`
- `HUGGINGFACE_API_KEY`, `HUGGINGFACE_MODEL`

**Catálogo**
- `CATALOG_PROVIDERS` — subconjunto separado por vírgula: `deezer,itunes,youtube,spotify`
- `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`
- `YOUTUBE_API_KEY`, `YTMUSIC_OAUTH_FILE`

**Enriquecimento de metadados**
- `LASTFM_API_KEY`
- `DISCOGS_TOKEN`

**MusicBrainz (banco local, fonte primária de gêneros/tags/data de lançamento)**
- `MUSICBRAINZ_DB_URL` — string de conexão Postgres
- `MUSICBRAINZ_ENABLED` — habilita/desabilita o enricher
- `MUSICBRAINZ_AUTOSTART` — sobe o stack Docker do MusicBrainz automaticamente no startup
- `MUSICBRAINZ_DOCKER_REPO` — caminho para o repositório clonado `musicbrainz-docker`

**Persistência**
- `DATABASE_URL` — padrão `sqlite+aiosqlite:///./backend/sonora.db`, sem configuração adicional necessária

## Como rodar

```bash
uv sync
uv run uvicorn app.main:app --reload --app-dir backend
```

Rode a partir da raiz do repositório, não de `backend/`: `config.py` resolve
`env_file=".env"` relativo ao diretório de trabalho, e o `.env` fica na raiz —
rodar de dentro de `backend/` perde silenciosamente `GROQ_API_KEY` e
`GOOGLE_AI_STUDIO_API_KEY` (o caminho v2 degrada sem aviso).

A aplicação sobe em `http://localhost:8000`. Rotas principais:

- `GET /` — chat, ou redireciona para `/generate` se não houver perfil salvo
- `GET /generate` — página de geração de perfil (texto ou importação de playlist)
- `GET /profile` — visualização/edição do perfil
- `POST /api/profile/generate-from-text` — gera perfil a partir de descrição textual
- `POST /api/profile/generate-from-playlist` — gera perfil a partir de playlist importada
- `POST /api/recommendations` — retorna recomendações ranqueadas

As tabelas do banco são criadas automaticamente no startup.

## Estrutura do projeto

```
backend/app/
├── api/            # rotas FastAPI (perfil, recomendações)
├── catalog/         # provedores de busca e enriquecimento (MusicBrainz, Last.fm, Discogs, Deezer/iTunes/YouTube/Spotify)
├── llm/             # provedores de LLM (Groq, Gemini — fluxo principal; SambaNova/NVIDIA/HuggingFace — fluxo legado) e prompts
├── models/           # modelos SQLAlchemy
├── services/         # geração de perfil, ranqueamento, deduplicação, importação de playlist
├── templates/        # páginas HTML servidas diretamente pelo FastAPI
├── config.py         # configurações (pydantic-settings, lê .env)
├── database.py       # engine assíncrono e criação de tabelas
└── main.py           # app FastAPI, lifespan, rotas de página
```
