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
| mid band | normal | 3 | 10 | 0 | 4 | 6 | 0 | 1.0 | 0.879 | 1.0 |
| mid band | no_metadata | 3 | 7 | 0 | 5 | 6 | 0 | 1.0 | 0.744 | 1.0 |
| mid band | naive | 3 | 10 | 0 | 8 | 6 | 0 | 0.833 | 0.781 | 0.889 |

## mid band (`mid`)

50 tracks, coverage genres 0.84, tags 0.28, country 0.92

| field | normal | no_metadata | naive |
|---|---|---|---|
| genres | shoegaze, alternative rock, dream pop, indie rock, j-rock, j-pop, indie pop, rock, post-hardcore, singer-songwriter | shoegaze, dream pop, indie rock, j-rock, noise pop, alternative rock, indie pop | shoegaze, dream pop, noise pop, indie rock, j-rock, alternative rock, indie pop, post-punk, post-rock, art pop, experimental rock, electropop |
| artists_core | 溶けない名前, SPOOL, Oeil, 宇宙ネコ子, Ako, HARU NEMURI | 溶けない名前, SPOOL, Oeil, 宇宙ネコ子, Ako, HARU NEMURI | 溶けない名前, SPOOL, Oeil, 宇宙ネコ子, HARU NEMURI |
| instruments | guitar, electric guitar, bass guitar, drums (drum set) | electric guitar, bass guitar, drums (drum set), synthesizer | electric guitar, bass guitar, drums (drum set), synthesizer, effects, drum machine, piano, acoustic guitar |
| avoid | - | - | - |

### normal

display_text:

> Centered around Japanese shoegaze, dream pop, and alternative rock
> Reverberant, layered electric guitars paired with dynamic bass and drums
> Hazy, atmospheric textures with prominent melodies
> Driving, melodic j-rock songwriting contrasted with ethereal soundscapes
> Occasional branches into art pop, post-hardcore intensity, and indie pop

recommendation_brief:

> A dedicated taste for Japanese shoegaze and dream pop defined by swirling reverb, layered guitars, and introspective melodies. The core balances shimmering wall-of-sound indie rock with occasional shifts into expressive art pop and post-hardcore dynamics. Almost entirely Japanese-language indie and alternative music spanning ethereal moods to high-energy rock arrangements.

### no_metadata

display_text:

> Japanese indie rock and shoegaze with dense, shimmering textures
> Heavy emphasis on reverb-soaked electric guitars and dynamic basslines
> Dream pop aesthetics featuring ethereal, airy vocals
> Melancholic, introspective atmospheres and evocative melodies
> Touches of art rock, spoken-word intensity, and bedroom pop charm

recommendation_brief:

> A focused blend of Japanese shoegaze, dream pop, and alternative rock characterized by swirling, reverb-drenched electric guitars and delicate, ethereal vocals. Tempos generally sit at a steady, introspective mid-pace, weaving dynamic walls of distortion with quiet, melancholic moments. The vast majority of the music comes from the Japanese indie and shoegaze scene, complemented by subtle art rock and indie pop inflections.

### naive

display_text:

> Japanese Shoegaze & Dream Pop Focus
> Deep immersion in atmospheric indie rock
> Wall-of-sound guitar textures & heavy reverb
> Melancholic, ethereal, and introspective vocals
> Key artists: 溶けない名前, SPOOL, Oeil
> Accentuated by Uchuu Nekoko, Haru Nemuri, and Ako

recommendation_brief:

> Focus on Japanese shoegaze, dream pop, and ethereal indie rock characterized by swirling distortion and wistful vocals. Recommend artists that bridge lush noise pop and melodic post-punk in the style of SPOOL, Tokenai Namae, and Uchuu Nekoko.
