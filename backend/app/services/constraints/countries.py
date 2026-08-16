"""Country strings → ISO-3166 alpha-2 (spec §5.7).

Static table over the PT/EN planner vocabulary for common markets; valid
alpha-2 codes pass through. Unmappable values are dropped by the builder,
logged, never guessed.

Also the enrichment boundary's name→code map (spec §9): MusicBrainz reports an
artist country as an English NAME, and downstream compares codes only.
"""
from app.catalog.text_normalize import normalize_dedup_key

# Keys are normalize_dedup_key'd, so diacritics are already stripped
# ("japão" → "japao") and lookups are casefold-stable.
_COUNTRY_TABLE = {
    "brasil": "BR", "brazil": "BR",
    "japao": "JP", "japan": "JP",
    "coreia": "KR", "coreia do sul": "KR", "korea": "KR", "south korea": "KR",
    "eua": "US", "estados unidos": "US", "usa": "US", "united states": "US",
    "america": "US",
    "uk": "GB", "reino unido": "GB", "united kingdom": "GB",
    "inglaterra": "GB", "england": "GB",
    "franca": "FR", "france": "FR",
    "alemanha": "DE", "germany": "DE",
    "espanha": "ES", "spain": "ES",
    "italia": "IT", "italy": "IT",
    "portugal": "PT",
    "canada": "CA",
    "mexico": "MX",
    "argentina": "AR",
    "colombia": "CO",
    "chile": "CL",
    "cuba": "CU",
    "jamaica": "JM",
    "suecia": "SE", "sweden": "SE",
    "noruega": "NO", "norway": "NO",
    "finlandia": "FI", "finland": "FI",
    "dinamarca": "DK", "denmark": "DK",
    "islandia": "IS", "iceland": "IS",
    "irlanda": "IE", "ireland": "IE",
    "holanda": "NL", "paises baixos": "NL", "netherlands": "NL",
    "belgica": "BE", "belgium": "BE",
    "austria": "AT",
    "suica": "CH", "switzerland": "CH",
    "polonia": "PL", "poland": "PL",
    "grecia": "GR", "greece": "GR",
    "turquia": "TR", "turkey": "TR",
    "russia": "RU",
    "china": "CN",
    "india": "IN",
    "australia": "AU",
    "nigeria": "NG",
    "africa do sul": "ZA", "south africa": "ZA",
    "peru": "PE",
    "venezuela": "VE",
    "uruguai": "UY", "uruguay": "UY",
    "equador": "EC", "ecuador": "EC",
    "bolivia": "BO",
    "paraguai": "PY", "paraguay": "PY",
    "republica dominicana": "DO", "dominican republic": "DO",
    "porto rico": "PR", "puerto rico": "PR",
    "nova zelandia": "NZ", "new zealand": "NZ",
    "republica tcheca": "CZ", "tchequia": "CZ",
    "czechia": "CZ", "czech republic": "CZ",
    "hungria": "HU", "hungary": "HU",
    "romenia": "RO", "romania": "RO",
    "ucrania": "UA", "ukraine": "UA",
    "croacia": "HR", "croatia": "HR",
    "servia": "RS", "serbia": "RS",
    "israel": "IL",
    "filipinas": "PH", "philippines": "PH",
    "indonesia": "ID",
    "malasia": "MY", "malaysia": "MY",
    "singapura": "SG", "singapore": "SG",
    "tailandia": "TH", "thailand": "TH",
    "vietna": "VN", "vietnam": "VN",
    "taiwan": "TW",
    "hong kong": "HK",
    "egito": "EG", "egypt": "EG",
    "marrocos": "MA", "morocco": "MA",
    "gana": "GH", "ghana": "GH",
    "quenia": "KE", "kenya": "KE",
    "senegal": "SN",
    "angola": "AO",
    "mocambique": "MZ", "mozambique": "MZ",
    "cabo verde": "CV", "cape verde": "CV",
}


# ISO-3166-1 alpha-2 assigned codes — the passthrough validator. A 2-letter
# string outside this set ("ZZ") is unmappable and gets dropped (§5.7).
_ISO_ALPHA2 = frozenset(
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI "
    "BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN "
    "CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK "
    "FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM "
    "HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN "
    "KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK "
    "ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP "
    "NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW "
    "SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF "
    "TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI "
    "VN VU WF WS YE YT ZA ZM ZW".split()
)


def to_alpha2(value: str) -> str | None:
    """Map a planner country string to an alpha-2 code, or None if unmappable.

    Table first so "uk" resolves to GB, not a literal "UK" passthrough.
    """
    key = normalize_dedup_key(value)
    if key in _COUNTRY_TABLE:
        return _COUNTRY_TABLE[key]
    code = key.upper()
    return code if code in _ISO_ALPHA2 else None
