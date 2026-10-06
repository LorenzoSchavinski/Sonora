"""Fixed user-facing replies, written per profile language: the deterministic
paths that never reach an LLM still answer in the listener's language."""

_REPLIES = {
    "profile_proposal": {
        "en": (
            "Here's the profile change I'd make:\n{summary}\n"
            "Accept it to apply, or reject it to keep your profile as it is."
        ),
        "pt-BR": (
            "Essa é a mudança que eu faria no seu perfil:\n{summary}\n"
            "Aceite para aplicar, ou rejeite para manter seu perfil como está."
        ),
    },
    "profile_apology": {
        "en": "I couldn't update your profile right now. Could you try again in a moment?",
        "pt-BR": "Não consegui atualizar seu perfil agora. Pode tentar de novo daqui a pouco?",
    },
    "profile_nothing_new": {
        "en": "Nothing new to remember there; your profile already covers it.",
        "pt-BR": "Nada novo pra lembrar aí; seu perfil já cobre isso.",
    },
    "chitchat_fallback": {
        "en": "Hi! Tell me what you'd like to listen to and I'll recommend something.",
        "pt-BR": "Oi! Me diz o que você quer ouvir e eu recomendo alguma coisa.",
    },
    "fallback_followup": {
        "en": (
            "I couldn't quite understand your request. Could you rephrase it, "
            "saying what you'd like to listen to?"
        ),
        "pt-BR": (
            "Não entendi muito bem seu pedido. Pode reformular, dizendo o que "
            "você quer ouvir?"
        ),
    },
    "outage_apology": {
        "en": "We're having technical trouble right now. Please try again in a moment.",
        "pt-BR": "Estamos com um problema técnico agora. Tenta de novo daqui a pouco, por favor.",
    },
    "conflict_artist": {
        "en": (
            "You asked for more music by {artist}, but also asked to exclude that "
            "artist. Could you clarify which you prefer?"
        ),
        "pt-BR": (
            "Você pediu mais músicas de {artist}, mas também pediu para excluir "
            "esse artista. Pode me dizer qual das duas coisas você prefere?"
        ),
    },
    "conflict_avoid": {
        "en": (
            "You told me you hate {terms}, but this request goes against that. "
            "Do you still want me to go ahead?"
        ),
        "pt-BR": (
            "Você me disse que odeia {terms}, mas está pedindo agora. "
            "Quer mesmo?"
        ),
    },
    # Joins the last two of the avoid terms one conflict question names.
    "term_list": {
        "en": "{rest} and {last}",
        "pt-BR": "{rest} e {last}",
    },
    "conflict_genre": {
        "en": (
            "You asked for the genre {genre}, but also asked to exclude it. "
            "Could you clarify which you prefer?"
        ),
        "pt-BR": (
            "Você pediu o gênero {genre}, mas também pediu para excluí-lo. "
            "Pode me dizer qual das duas coisas você prefere?"
        ),
    },
    # Backfill justifications. Genre terms, artist names and country codes are
    # injected verbatim, never translated.
    "backfill_more_by_artist": {
        "en": "One more from {artist}'s catalog that you might enjoy.",
        "pt-BR": "Mais uma de {artist} que você pode curtir.",
    },
    "backfill_seed_neighbor": {
        "en": "Close in style to {seed}, so you might enjoy it.",
        "pt-BR": "Tem um estilo parecido com {seed}, então você pode curtir.",
    },
    "backfill_genre_match": {
        "en": "Matches the {genre} direction of your request, so you might enjoy it.",
        "pt-BR": "Combina com a pegada {genre} do seu pedido, então você pode curtir.",
    },
    "backfill_genre_direction": {
        "en": "Matches the genre direction of your request, so you might enjoy it.",
        "pt-BR": "Combina com a direção de gênero do seu pedido, então você pode curtir.",
    },
    "backfill_country_match": {
        "en": "By an artist from {country}, matching the country you asked for.",
        "pt-BR": "De um artista de {country}, o país que você pediu.",
    },
    "backfill_novelty": {
        "en": "A step outside your usual listening, picked so you can explore something new.",
        "pt-BR": "Um passo fora do que você costuma ouvir, pra você explorar algo novo.",
    },
    "backfill_unverified_genre": {
        "en": (
            "Ranked high for your request; we could not verify its genre, "
            "so it may not be an exact match."
        ),
        "pt-BR": (
            "Ficou bem colocada no seu pedido; não conseguimos confirmar o gênero, "
            "então pode não ser um encaixe exato."
        ),
    },
    "backfill_unverified_country": {
        "en": (
            "Ranked high for your request; we could not verify its country, "
            "so it may not be an exact match."
        ),
        "pt-BR": (
            "Ficou bem colocada no seu pedido; não conseguimos confirmar o país, "
            "então pode não ser um encaixe exato."
        ),
    },
    "backfill_top_ranked": {
        "en": "Among the top-ranked tracks for your request — you might enjoy it.",
        "pt-BR": "Está entre as faixas melhor colocadas para o seu pedido — você pode curtir.",
    },
    "shortage": {
        "en": (
            "Only {delivered} track(s) matched your request after verification; "
            "a broader request may find more."
        ),
        "pt-BR": (
            "Só {delivered} faixa(s) combinaram com seu pedido depois da checagem; "
            "um pedido mais amplo pode achar mais."
        ),
    },
    # Shortage sentences: all a listener hears about an empty turn, naming how
    # much of the search ran and never a part of the system.
    "shortage_cause_not_searched": {
        "en": (
            "The search could not be completed, so nothing is known about this "
            "request either way."
        ),
        "pt-BR": (
            "A busca não pôde ser concluída, então não sabemos nada sobre esse "
            "pedido nem a favor nem contra."
        ),
    },
    "shortage_cause_partly_searched": {
        "en": (
            "The search could only partly run, so we cannot be sure whether "
            "matching tracks exist."
        ),
        "pt-BR": (
            "A busca só rodou em parte, então não dá pra ter certeza se existem "
            "faixas que combinam."
        ),
    },
    "shortage_cause_nothing_found": {
        "en": "The search ran and found nothing for this request.",
        "pt-BR": "A busca rodou e não achou nada para esse pedido.",
    },
    "shortage_cause_all_removed": {
        "en": "Tracks were suggested, but none of them could be recommended.",
        "pt-BR": "Algumas faixas foram sugeridas, mas nenhuma delas pôde ser recomendada.",
    },
    # Unresolved seed references, one line each.
    "reference_artist_lookup_failed": {
        "en": (
            'The artist reference "{name}" was never looked up: the query failed '
            "with a technical error, so nothing is known about it either way."
        ),
        "pt-BR": (
            'A referência de artista "{name}" nunca foi consultada: a consulta '
            "falhou por um erro técnico, então não sabemos nada sobre ela."
        ),
    },
    "reference_song_lookup_failed": {
        "en": (
            'The song reference "{name}" was never looked up: the query failed '
            "with a technical error, so nothing is known about it either way."
        ),
        "pt-BR": (
            'A referência de música "{name}" nunca foi consultada: a consulta '
            "falhou por um erro técnico, então não sabemos nada sobre ela."
        ),
    },
    "reference_artist_not_found": {
        "en": 'The artist reference "{name}" could not be found in our data.',
        "pt-BR": 'Não achamos a referência de artista "{name}" nos nossos dados.',
    },
    "reference_song_not_found": {
        "en": 'The song reference "{name}" could not be found in our data.',
        "pt-BR": 'Não achamos a referência de música "{name}" nos nossos dados.',
    },
    # Binding constraints, spelled out. Genre terms and country codes are
    # injected verbatim, never translated.
    "facts_genres_exclusive": {
        "en": "Requested genres (exclusively): {genres}.",
        "pt-BR": "Gêneros pedidos (somente esses): {genres}.",
    },
    "facts_genres_preferred": {
        "en": "Requested genres (preferably): {genres}.",
        "pt-BR": "Gêneros pedidos (de preferência): {genres}.",
    },
    "facts_countries_exclusive": {
        "en": "Requested artist countries (exclusively): {countries}.",
        "pt-BR": "Países de origem pedidos (somente esses): {countries}.",
    },
    "facts_countries_preferred": {
        "en": "Requested artist countries (preferably): {countries}.",
        "pt-BR": "Países de origem pedidos (de preferência): {countries}.",
    },
    "facts_excluded_genres": {
        "en": "Excluded genres: {genres}.",
        "pt-BR": "Gêneros excluídos: {genres}.",
    },
    # Request descriptors: the clause naming what was searched.
    "descriptor_more_by_artist": {
        "en": "more tracks by {artist}",
        "pt-BR": "mais faixas de {artist}",
    },
    "descriptor_similar_to": {
        "en": "music similar to {seeds}",
        "pt-BR": "músicas parecidas com {seeds}",
    },
    "descriptor_genres": {
        "en": "{genres} tracks",
        "pt-BR": "faixas de {genres}",
    },
    "descriptor_countries": {
        "en": "tracks from {countries}",
        "pt-BR": "faixas de {countries}",
    },
    "descriptor_request": {
        "en": "your request",
        "pt-BR": "seu pedido",
    },
    # Responder-failure summaries. `{descriptor}` follows the same language.
    "fallback_delivered": {
        "en": "We found {delivered} verified track(s) matching {descriptor}.",
        "pt-BR": "Encontramos {delivered} faixa(s) conferida(s) para {descriptor}.",
    },
    "fallback_technical": {
        "en": "We hit a technical problem while working on {descriptor}.",
        "pt-BR": "Tivemos um problema técnico ao buscar {descriptor}.",
    },
    "fallback_technical_retry": {
        "en": "Please try the same request again in a moment.",
        "pt-BR": "Tenta o mesmo pedido de novo daqui a pouco, por favor.",
    },
    "fallback_no_match": {
        "en": "We could not find any tracks matching {descriptor}.",
        "pt-BR": "Não encontramos nenhuma faixa que combine com {descriptor}.",
    },
    "fallback_no_match_broaden": {
        "en": "Could you broaden or adjust the request?",
        "pt-BR": "Pode ampliar ou ajustar o pedido?",
    },
}


def text(key: str, language: str) -> str:
    return _REPLIES[key][language]
