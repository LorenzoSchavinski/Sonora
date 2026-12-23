# Sonora

[Versão em português](README.md)

Graduation thesis in Information Systems at PUCRS, by Lorenzo Schavinski
Eulalio de Souza, advised by Michael da Costa Móra. The thesis is
available as an [English translation](monografia/en/thesis.pdf) and as the
[Portuguese original](monografia/monografia.pdf), with the LaTeX sources in
`monografia/en/` and `monografia/`.

Sonora is a conversational music recommendation system. Users describe their
taste in natural language or import a public playlist (Spotify, YouTube Music or
Deezer). Sonora creates a persistent taste profile and answers each chat message
with tracks verified in real catalogs and ranked according to that profile.

The system uses Retrieval-Augmented Generation (RAG) in two ways:

- **Standard RAG, when importing a playlist:** each track is enriched with metadata
  from MusicBrainz, Deezer, Last.fm and Discogs, and only then does the LLM write the
  taste profile based on that data.
- **A RAG variant, when proposing songs:** the LLM receives context fetched from music
  sources, proposes the tracks, and each one is checked against the catalogs before
  it is shown.

The backend uses FastAPI with async SQLAlchemy on SQLite. The client is the
Flutter app in `mobile/`.

## Status

The project is complete. The server used during the thesis has been shut down. To
use the system, run the backend locally and point the app to it.

## How it works

1. **Profile**: from the user's text or the tracks in the imported playlist, an
   LLM produces a structured profile (profile text, a summary shown to the user
   and taste features).
2. **Planning**: each message goes through the Planner (`PLANNER`), which chooses
   the action (`recommend`, `ask_followup`, `update_profile`, `chitchat`) and
   extracts the intent of that turn. A deterministic builder then resolves the
   constraints (requested or excluded artists and genres, country, novelty).
3. **Proposal and verification**: an LLM, the Proposer (`PROPOSER`), proposes
   tracks based on the intent and the profile. Each proposal is checked in the
   configured catalogs (`CATALOG_PROVIDERS`: Deezer, iTunes, YouTube Music,
   Spotify). Nothing reaches the user unless it was found in a real catalog.
   "More from this artist" turns skip the Proposer and sample the artist's
   discography.
4. **Enrichment**: verified candidates receive genres, tags, release date and
   similar data through the MusicBrainz → Last.fm → Deezer → Discogs cascade.
5. **Filters and ranking**: tracks already seen and those blocked by the
   constraints are discarded. The rest are sorted by an intent-aware ranker.
6. **Response**: an LLM, the Responder (`RESPONDER`), writes the final reply with
   a reason for each track. The reply is validated deterministically before it is
   delivered.

## Requirements

- Python >= 3.11
- [uv](https://docs.astral.sh/uv/)
- Docker, only to run the local MusicBrainz database
- Flutter, for the app (see [`mobile/README.en.md`](mobile/README.en.md))

## Configuration

Copy `.env.example` to `.env` in the repository root. That file is the reference
for the available variables.

### LLM roles

Each of the four roles (`PLANNER`, `PROPOSER`, `PROFILE`, `RESPONDER`) uses
`<ROLE>_PROVIDER` and `<ROLE>_MODEL`. The accepted providers are `gemini`, `groq`
and `vercel`. `.env.example` already contains the configuration used in the
thesis, so you only need to fill in the keys. That configuration is:

- Planner: `vercel` with `google/gemini-2.5-flash-lite`
- Proposer, profile generation (`PROFILE`) and Responder: `gemini` with
  `gemini-3.8-flash`
- fallback for all roles: `groq` with `openai/gpt-oss-120b`

It requires three keys:

- `AI_GATEWAY_API_KEY` (Vercel AI Gateway)
- `GOOGLE_AI_STUDIO_API_KEY` (Gemini)
- `GROQ_API_KEY` (Groq)

### Optional

- `LASTFM_API_KEY` and `DISCOGS_TOKEN`: additional enrichment.
- `DEEPL_API_KEY`: translates the profile summary into Brazilian Portuguese.
  Without it, the summary stays in English.
- `SPOTIFY_CLIENT_ID` and `SPOTIFY_CLIENT_SECRET`: Spotify search. After filling
  them in, add `spotify` to `CATALOG_PROVIDERS`.

### MusicBrainz

Optional. It requires a local MusicBrainz database
([musicbrainz-docker](https://github.com/metabrainz/musicbrainz-docker)),
`MUSICBRAINZ_DB_URL` pointing to it and the `app_search` schema, created from the
repository root:

```powershell
uv run python backend/scripts/build_mb_search_index.py
```

The musicbrainz-docker stack must be running with the database already imported
(its README explains the import). By default, the stack does not expose Postgres
to the host. To publish port 5432, run `admin/configure add publishing-db-port`
and then `docker compose up -d` in your musicbrainz-docker clone. Building the
schema takes about 20 minutes.

A "more from this artist" request samples the artist's discography in
MusicBrainz. For artists it does not include, or without MusicBrainz, the list
comes from Last.fm (requires `LASTFM_API_KEY`) and, if that returns no tracks,
from Deezer. The system works without MusicBrainz. To skip the connection
attempt, set `MUSICBRAINZ_ENABLED=false`.

`GET /health` shows the backend status.

## Running

Run these commands from the repository root, where `.env` is located.

```powershell
uv sync
uv run python backend/alembic/migrate.py
uv run uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8765
```

The migration is required. The backend does not start with an outdated schema.

The application runs at `http://localhost:8765`, the port the app uses. With the
backend running, the full list of routes and their fields is at
`http://localhost:8765/docs`.

### First use of the API

1. `POST /api/auth/register` with `{"email": "...", "password": "..."}` (password
   of at least 8 characters). Returns `{"user_id": "..."}`.
2. `POST /api/auth/login` with the same body. Returns `{"token": "..."}`. Send
   `Authorization: Bearer <token>` in all subsequent calls.
3. `POST /api/profile/generate-from-text` with `{"description": "...",
   "language": "pt-BR"}`. Returns 202 with `{"job_id": "..."}`. Poll
   `GET /api/profile/jobs/{job_id}` until `status` becomes `succeeded`.
4. `POST /api/conversations`, with no body. Returns `{"id": ...}`.
5. `POST /api/recommendations` with `{"conversation_id": <id>, "message": "..."}`.

## Tests

```powershell
uv run pytest
```

## Known limitations

- Stored audio preview URLs expire, and nothing renews them.
- The committed app points to the old server's IP. See
  [`mobile/README.en.md`](mobile/README.en.md) to change it before building.
- The HTML pages in `backend/app/templates/` are a discontinued prototype from the
  first phase of the thesis. They have no login and do not work with the current
  API.

## License

MIT. See [`LICENSE`](LICENSE).
