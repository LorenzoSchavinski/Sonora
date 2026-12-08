# profile ablation

requested: gemini:gemini-3.8-flash (fallback None); served: gemini:gemini-3.8-flash; rows: 9

## rubric

- genre accuracy: the genres describe what the playlist actually sounds like
- specificity: the profile names scenes and traits, not generic labels
- hallucination: 5 means no invented artists, genres, or facts
- usefulness: a recommender could act on this profile

Score each 1 to 5 from the rep 1 blocks below.

| playlist | arm | genre accuracy | specificity | hallucination | usefulness | notes |
|---|---|---|---|---|---|---|
| mid band | normal |   |   |   |   |   |
| mid band | no_metadata |   |   |   |   |   |
| mid band | naive |   |   |   |   |   |

## summary

Medians over reps. 2+ track recall: share of playlist artists with 2+ tracks named in artists_core.

| playlist | arm | reps ok | genres | empty genres | instruments | artists_core | not in playlist | 2+ track recall | genre jaccard | artists jaccard |
|---|---|---|---|---|---|---|---|---|---|---|
| mid band | normal | 3 | 6 | 0 | 3 | 6 | 0 | 1.0 | 0.905 | 1.0 |
| mid band | no_metadata | 3 | 5 | 0 | 3 | 6 | 0 | 1.0 | 1.0 | 1.0 |
| mid band | naive | 3 | 7 | 0 | 5 | 8 | 0 | 1.0 | 0.778 | 0.917 |

## mid band (`mid`)

60 tracks, coverage genres 0.967, tags 0.1, country 0.833

| field | normal | no_metadata | naive |
|---|---|---|---|
| genres | thrash metal, black metal, speed metal, heavy metal, metal, death metal | thrash metal, speed metal, black metal, heavy metal, metal | thrash metal, speed metal, black metal, heavy metal, death metal, crossover thrash, metal |
| artists_core | Nocturnal, Hexecutor, Slaughter Messiah, Witchburner, Incinerator, Hellbringer | Nocturnal, Hexecutor, Slaughter Messiah, Witchburner, Incinerator, Hellbringer | Nocturnal, Hexecutor, Slaughter Messiah, Witchburner, Incinerator, Hellbringer, Cruel Force, Deathhammer |
| instruments | electric guitar, drums (drum set), bass guitar | electric guitar, bass guitar, drums (drum set) | electric guitar, bass guitar, drums (drum set), snare drum, bass drum, cymbal |
| avoid | - | - | electronic pop, clean vocal metalcore, modern radio rock, smooth jazz, hip hop |

### normal

display_text:

> Dominant focus on blackened thrash metal and aggressive speed metal
> Raw, blistering guitar riffs and rapid drum tempos reminiscent of 80s underground metal
> Prominent representation of German black/thrash acts like Nocturnal and Witchburner
> Harsh, snarling vocal delivery combined with dark, occult themes
> Frequent features from international underground scenes across Germany, Scandinavia, Australia, and Brazil
> Fast, relentless instrumentation driven by distorted electric guitar and aggressive percussion

recommendation_brief:

> A relentless and aggressive sound firmly rooted in underground blackened thrash metal, speed metal, and first-wave black metal traditions. The music is characterized by blistering tempos, raw and distorted electric guitars, fierce percussion, and harsh snarling vocals with occult themes. Recommendations should prioritize fast, unpolished, and abrasive metal tracks from the global underground speed and thrash scenes.

### no_metadata

display_text:

> High-octane blackened thrash and underground speed metal
> Relentless double-kick drumming, blast beats, and rapid tempo shifts
> Aggressive, distorted electric guitar riffs and soaring solos
> Raw, snarled, and raspy harsh vocals
> Strong presence of Nocturnal anchoring unpolished, old-school extreme metal
> Fast, intense riffing from bands like Hexecutor, Witchburner, and Slaughter Messiah

recommendation_brief:

> A visceral and fast-paced mix centered entirely on blackened thrash and raw speed metal. Tracks are defined by blistering tempos, gritty electric guitar riffs, aggressive drum work, and raspy, abrasive vocals with an old-school production edge. The sound stays unified in its dark, chaotic, and uncompromising extreme metal energy.

### naive

display_text:

> Underground blackened thrash
> Savage old-school speed metal
> Raw, abrasive guitar assault
> Teutonic & South American thrash influence
> Furious double-kick and d-beat drums
> Occult and dark lyrical themes
> Featured artists: Nocturnal, Hexecutor, Witchburner
> High-energy, relentless pacing
> Uncompromising underground metal purity

recommendation_brief:

> Focus on raw, aggressive blackened thrash and old-school speed metal. Prioritize high-tempo riffs, harsh vocals, and unpolished underground productions similar to bands like Nocturnal, Desaster, and Cruel Force. Avoid overly polished modern metal, clean melodic vocals, or mainstream metalcore.
