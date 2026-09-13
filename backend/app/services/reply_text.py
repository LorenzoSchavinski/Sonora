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
            "You told me you hate {genre}, but you're asking for it now. "
            "Do you really want it?"
        ),
        "pt-BR": (
            "Você me disse que odeia {genre}, mas está pedindo agora. "
            "Quer mesmo?"
        ),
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
}


def text(key: str, language: str) -> str:
    return _REPLIES[key][language]
