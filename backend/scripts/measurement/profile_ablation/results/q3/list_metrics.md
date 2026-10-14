# profile ablation

requested: gemini:gemini-3.8-flash (fallback None); served: gemini:gemini-3.8-flash; rows: 36

## rubric

- genre accuracy: the genres describe what the playlist actually sounds like
- specificity: the profile names scenes and traits, not generic labels
- hallucination: 5 means no invented artists, genres, or facts
- usefulness: a recommender could act on this profile

Score each 1 to 5 from the rep 1 blocks below.

| playlist | arm | genre accuracy | specificity | hallucination | usefulness | notes |
|---|---|---|---|---|---|---|
| Whole playlist | normal |   |   |   |   |   |
| Whole playlist | no_metadata |   |   |   |   |   |
| Whole playlist | naive |   |   |   |   |   |
| popular | normal |   |   |   |   |   |
| popular | no_metadata |   |   |   |   |   |
| popular | naive |   |   |   |   |   |
| middle | normal |   |   |   |   |   |
| middle | no_metadata |   |   |   |   |   |
| middle | naive |   |   |   |   |   |
| obscure | normal |   |   |   |   |   |
| obscure | no_metadata |   |   |   |   |   |
| obscure | naive |   |   |   |   |   |

## summary

Medians over reps. 2+ track recall: share of playlist artists with 2+ tracks named in artists_core.

| playlist | arm | reps ok | genres | empty genres | instruments | artists_core | not in playlist | 2+ track recall | genre jaccard | artists jaccard |
|---|---|---|---|---|---|---|---|---|---|---|
| Whole playlist | normal | 3 | 12 | 0 | 9 | 15 | 0 | 1.0 | 0.504 | 1.0 |
| Whole playlist | no_metadata | 3 | 10 | 0 | 6 | 15 | 0 | 1.0 | 0.568 | 1.0 |
| Whole playlist | naive | 3 | 12 | 0 | 10 | 8 | 0 | 0.533 | 0.592 | 0.818 |
| popular | normal | 3 | 11 | 0 | 7 | 6 | 0 | 1.0 | 0.695 | 1.0 |
| popular | no_metadata | 3 | 10 | 0 | 6 | 6 | 0 | 1.0 | 0.502 | 1.0 |
| popular | naive | 3 | 10 | 0 | 7 | 7 | 0 | 1.0 | 0.593 | 0.81 |
| middle | normal | 3 | 10 | 0 | 4 | 4 | 0 | 1.0 | 0.889 | 1.0 |
| middle | no_metadata | 3 | 8 | 0 | 6 | 4 | 0 | 1.0 | 0.457 | 1.0 |
| middle | naive | 3 | 11 | 0 | 8 | 8 | 0 | 1.0 | 0.457 | 0.852 |
| obscure | normal | 3 | 6 | 0 | 0 | 2 | 0 | 1.0 | 0.492 | 1.0 |
| obscure | no_metadata | 3 | 6 | 0 | 4 | 2 | 0 | 1.0 | 0.637 | 1.0 |
| obscure | naive | 3 | 12 | 0 | 8 | 5 | 0 | 1.0 | 0.605 | 0.69 |

## Whole playlist (`whole`)

99 tracks, coverage genres 0.687, tags 0.566, country 0.616

| field | normal | no_metadata | naive |
|---|---|---|---|
| genres | j-rock, j-pop, metal, gothic metal, symphonic metal, deathcore, power metal, alternative metal, post-hardcore, alternative rock, rock, screamo | j-rock, alternative rock, post-hardcore, symphonic metal, metalcore, heavy metal, pop rock, j-pop, melodic metalcore | j-rock, symphonic metal, post-hardcore, melodic metalcore, progressive metal, alternative metal, power metal, j-pop, pop rock, alternative rock, electronic rock, art rock |
| artists_core | TOKYO TEFUTEFU, Ave Mujica, TK from Ling tosite sigure, Tsukuyomi, 波羅ノ鬼, Imperial Circus Dead Decadence, TOGENASHI TOGEARI, Not Secured,Loose Ends, Hoshimachi Suisei, BABYMETAL, Foreground Eclipse, Kano, Konomi Suzuki, DECO*27, Morfonica | TOKYO TEFUTEFU, Ave Mujica, TK from Ling tosite sigure, Tsukuyomi, 波羅ノ鬼, Imperial Circus Dead Decadence, TOGENASHI TOGEARI, Not Secured,Loose Ends, Hoshimachi Suisei, BABYMETAL, Foreground Eclipse, Kano, Konomi Suzuki, DECO*27, Morfonica | TOKYO TEFUTEFU, Ave Mujica, TK from Ling tosite sigure, Tsukuyomi, Imperial Circus Dead Decadence, BABYMETAL, TOGENASHI TOGEARI, Foreground Eclipse, Hoshimachi Suisei, Not Secured,Loose Ends, 波羅ノ鬼 |
| instruments | guitar, electric guitar, bass guitar, drums (drum set), piano, cello, violin, strings | electric guitar, bass guitar, drums (drum set), piano, synthesizer, strings | electric guitar, drums (drum set), bass guitar, synthesizer, piano, violin, strings, double bass, drum machine, orchestral |
| avoid | - | - | - |

### normal

display_text:

> Heavy focus on Japanese alternative rock, gothic metal, and symphonic power metal
> Strong alt-idol presence featuring dramatic, intense arrangements
> Technical and emotive rock compositions with intricate rhythm sections and strings
> Theatrical symphonic metal characterized by aggressive blast beats and soaring melodies
> Dynamic shifts between heavy distorted guitars, melodic synth passages, and classical instruments
> Prominent use of piano, violin, and cello within high-energy rock and metal tracks
> Frequent intersection with Japanese media, anime themes, and virtual singer scenes
> Minor presence of electronicore, post-hardcore, and melodic death metal

recommendation_brief:

> Center of this taste is high-intensity Japanese rock and metal balancing intricate symphonic or progressive instrumentation with emotive, dynamic vocal arrangements. Sound ranges from theatrical gothic metal and blackened melodic death metal to polished alt-idol rock and post-hardcore, driven by fast tempos, driving drum kits, electric guitars, and frequent strings or piano. The vast majority consists of contemporary Japanese-language rock, metal, and anime/game-adjacent music.

### no_metadata

display_text:

> Intense Japanese alternative rock and theatrical metal
> Complex post-hardcore with soaring, emotionally driven vocals as seen in TK from Ling tosite sigure
> Heavy alt-idol and gothic rock textures anchored by TOKYO TEFUTEFU
> Symphonic melodic metal and melodic hardcore energy
> High-tempo, dynamic rhythm sections with intricate electric guitar leads
> Dramatic anime-adjacent and multimedia project rock themes
> Blends of symphonic strings and heavy distortion
> Expressive female lead vocals spanning melodic pop-rock to extreme metal screaming

recommendation_brief:

> The core of this sound is high-energy, dramatic Japanese alternative rock and post-hardcore accented by symphonic metal and heavy alt-idol production. Driven by intricate electric guitar riffs, rapid drumming, and soaring, emotive vocals that range from polished clean melodies to aggressive screams, the selection stays almost entirely within modern Japanese rock scenes. Secondary touches include anisong-style melodic rock, doujin melodic metalcore, and electronic-tinted pop-rock.

### naive

display_text:

> Dramatic Japanese Rock & Metal
> Symphonic and Technical Metalcore
> Alternative Idol and Gothic Heavy Soundscapes
> Intense Post-Hardcore & Screamo Melodics
> Anime & VTuber Pop-Rock Projects
> Key Artists: TOKYO TEFUTEFU, Ave Mujica, TK from Ling tosite sigure

recommendation_brief:

> Focus on high-intensity Japanese rock, metalcore, and alt-idol acts featuring dramatic vocal delivery, technical guitar work, and symphonic or progressive structures. Recommended tracks should match the theatrical intensity and melodic velocity of Ave Mujica, Imperial Circus Dead Decadence, and TK from Ling tosite sigure.

## popular (`popular`)

25 tracks, coverage genres 0.92, tags 0.64, country 0.92

| field | normal | no_metadata | naive |
|---|---|---|---|
| genres | j-rock, rock, j-pop, metal, alternative metal, progressive metal, death metal, alternative rock, power metal, heavy metal | j-rock, alternative rock, post-hardcore, math rock, metal, melodic death metal, symphonic metal, power metal, pop rock, dance-pop | j-rock, post-hardcore, alternative rock, power metal, symphonic metal, kawaii metal, melodic metalcore, j-pop, art rock, heavy metal |
| artists_core | TK from Ling tosite sigure, Hoshimachi Suisei, BABYMETAL, Kano, DECO*27, Imperial Circus Dead Decadence | TK from Ling tosite sigure, Hoshimachi Suisei, BABYMETAL, Imperial Circus Dead Decadence, DECO*27, Kano | TK from Ling tosite sigure, BABYMETAL, Hoshimachi Suisei, Imperial Circus Dead Decadence, DECO*27, Kano, ONE OK ROCK |
| instruments | guitar, electric guitar, bass guitar, drums (drum set), piano, cello, violin | electric guitar, bass guitar, drums (drum set), piano, synthesizer, strings | electric guitar, drums (drum set), bass guitar, synthesizer, piano, strings, drum machine |
| avoid | - | - | - |

### normal

display_text:

> High-tension Japanese rock blending intricate guitar work and dynamic rhythm sections
> Dramatic and theatrical compositions incorporating strings, piano, and heavy breakdowns
> Virtual vocalist and VTuber pop showcasing bright vocal delivery and driving modern production
> Symphonic and melodic extreme metal with technical blast beats and aggressive shifts
> Pop-infused alternative metal combining idol vocal aesthetics with fast-paced heavy riffs
> Frequent use of cello, violin, and piano alongside traditional rock band instrumentation

recommendation_brief:

> The core of this taste is high-energy, theatrical Japanese rock and metal defined by fast tempos, dramatic dynamic shifts, and intense melodic vocal delivery. The sound balances technical, emotionally charged rock and symphonic extreme metal against vibrant virtual singer and VTuber pop productions. Nearly the entire collection centers on contemporary Japanese-language artists and vocalists.

### no_metadata

display_text:

> Centered around technical Japanese alternative rock, progressive post-hardcore, and melodic metal
> Dynamic guitar work ranging from intricate math-rock patterns to aggressive metal riffing
> Emotional and virtuosic vocal styles spanning raw falsettos, clean soaring melodies, and harsh growls
> Symphonic extreme metal layers featuring rapid blast beats and dramatic orchestrations
> Modern high-tempo Vocaloid and VTuber pop-rock blending digital synthesizers with live instrumentation
> Melodic sensibilities tied closely to Japanese rock, anime themes, and virtual singer scenes
> Key sonic touchpoints include TK from Ling tosite sigure, BABYMETAL, and Imperial Circus Dead Decadence

recommendation_brief:

> The sound centers on high-energy Japanese rock and metal driven by intricate electric guitars, dynamic tempo changes, and emotionally intense vocals ranging from piercing falsetto to theatrical growls. Flanking this core is polished, fast-paced electronic pop-rock with bright vocal production, synths, and driving percussion. The selection is almost entirely Japanese-language music balancing technical guitar instrumentation with dramatic modern production.

### naive

display_text:

> High-energy J-Rock & Post-Hardcore
> Emotional, complex guitars and expressive vocals
> TK from Ling tosite sigure fan favorite
> Symphonic Metal & Kawaii Metal power
> Virtual singers, Vocaloid & modern J-Pop
> Fast-paced drumming and technical virtuosic playing

recommendation_brief:

> The listener thrives on technical, dramatic Japanese rock, ranging from post-hardcore and progressive rock to symphonic power metal. Recommend fast-paced, melody-driven tracks featuring virtuoso guitar work, soaring vocals, and electronic or orchestral flourishes found in modern J-rock, metalcore, and high-energy J-pop.

## middle (`middle`)

25 tracks, coverage genres 0.88, tags 0.28, country 0.64

| field | normal | no_metadata | naive |
|---|---|---|---|
| genres | j-pop, j-rock, rock, pop rock, symphonic rock, metal, power metal, post-hardcore, screamo, kawaii metal | j-rock, alternative rock, metalcore, symphonic metal, power metal, pop punk, post-hardcore, pop rock, hard rock | j-rock, symphonic metal, alternative rock, power metal, melodic metalcore, post-hardcore, screamo, pop rock, metal, gothic metal, progressive rock, art rock |
| artists_core | Tsukuyomi, TOGENASHI TOGEARI, Morfonica, Foreground Eclipse | Tsukuyomi, TOGENASHI TOGEARI, Morfonica, Foreground Eclipse | Tsukuyomi, TOGENASHI TOGEARI, Morfonica, Foreground Eclipse, Ave Mujica, MyGO!!!!!, TEARS OF TRAGEDY, HAGANE, 眩暈SIREN |
| instruments | electric guitar, bass guitar, drums (drum set), piano, synthesizer, violin | electric guitar, bass guitar, drums (drum set), piano, synthesizer, violin | electric guitar, bass guitar, drums (drum set), synthesizer, piano, violin, strings, cymbal, snare drum, keyboard |
| avoid | - | - | - |

### normal

display_text:

> High-energy Japanese rock and melodic metal
> Fast-paced J-pop and anime-associated rock with driving rhythms
> Symphonic rock arrangements featuring dramatic string flourishes
> Post-hardcore and screamo intensity with aggressive vocal dynamics
> Technical power metal with soaring clean melodies and rapid guitar work
> Kawaii metal and alternative idol rock blending pop sensibility with heavy instrumentation
> Polished, modern Japanese production with emotional melodic arcs

recommendation_brief:

> The sound is centered on high-energy Japanese rock and metal featuring fast tempos, emotive melodic hooks, and polished modern production. Tracks alternate between dramatic symphonic pop rock and heavier subgenres such as power metal, post-hardcore, and screamo. The selection is almost exclusively Japanese-language rock and metal with female or high-register emotive vocals.

### no_metadata

display_text:

> High-energy Japanese rock and melodic metalcore
> Dynamic alt-rock with prominent piano and rhythmic drive, heard in Tsukuyomi
> Punchy, emotional pop-punk and alternative rock driven by TOGENASHI TOGEARI
> Fast-paced arrangements featuring heavy distorted guitars and melodic leads
> Post-hardcore and metalcore elements blending scream and clean vocals
> Symphonic rock flourishes highlighted by violin and keyboard layering
> Intense rhythms, active basslines, and double-bass drum kit work
> Polished, cinematic modern production with dramatic vocal delivery

recommendation_brief:

> The playlist is centered around high-energy Japanese rock and metal, characterized by fast tempos, melodic guitar riffs, and dramatic female lead vocals. The sound spans modern anime-aligned pop-punk, driving alt-rock with prominent piano, and heavier symphonic or post-hardcore metalcore styles. Tracks feature polished, powerful production driven by dynamic drums, soaring choruses, and intricate instrumental interplay.

### naive

display_text:

> Japanese Alternative Rock & J-Rock
> Symphonic Metal & Melodic Power Metal
> BanG Dream! & Girls Band Cry Projects
> Technical & Progressive Melodic Arrangements
> Emotionally Charged Female Vocals
> Violin-Infused Symphonic Rock
> Dynamic Screamo & Doujin Post-Hardcore Elements

recommendation_brief:

> Focus on high-energy, melodically rich Japanese rock and metal featuring prominent female vocals, technical guitar work, and symphonic or post-hardcore undertones. Ideal selections encompass J-rock, symphonic metal, and melodic metalcore closely linked to modern anime rock projects and independent doujin circles.

## obscure (`obscure`)

25 tracks, coverage genres 0.32, tags 0.88, country 0.28

| field | normal | no_metadata | naive |
|---|---|---|---|
| genres | j-pop, electronic, electronicore, deathcore, power metal, trance | j-rock, alternative rock, metalcore, post-hardcore, hard rock, rock | j-rock, alternative rock, post-hardcore, melodic metalcore, j-pop, electronic rock, power metal, screamo, industrial rock, gothic rock, dark wave, pop rock |
| artists_core | TOKYO TEFUTEFU, Not Secured,Loose Ends | TOKYO TEFUTEFU, Not Secured,Loose Ends | TOKYO TEFUTEFU, Not Secured,Loose Ends, SYU(from GALNERYUS), MAZE, zts |
| instruments | - | electric guitar, bass guitar, drums (drum set), synthesizer | electric guitar, bass guitar, drums (drum set), synthesizer, keyboard, piano, drum machine, strings |
| avoid | - | - | - |

### normal

display_text:

> Centred around Japanese alternative idol and j-pop styles
> Strong focus on dramatic alt-idol tracks featuring TOKYO TEFUTEFU
> Harsher electronic textures and rhythmic noise via Not Secured,Loose Ends
> Touches of Japanese metal including electronicore and neoclassical power metal
> Elements of doujin electronic trance and anime vocal pop
> High-energy, emotionally expressive Japanese-language music

recommendation_brief:

> Centred on Japanese alternative idol and dramatic j-pop, balancing energetic melodic vocal delivery with heavy and experimental textures. Harsher electronic sounds, rhythmic noise, and metalcore edge provide an intense contrast to emotional pop melodies. Tracks are almost entirely Japanese productions characterized by dynamic pacing and theatrical expression.

### no_metadata

display_text:

> Heavy Japanese alternative rock and metalcore elements
> Core focus on modern alternative idol sounds
> Dynamic, intense arrangements with high-energy guitar and drum work
> Occasional atmospheric electronic touches and soaring melodic balladry

recommendation_brief:

> The playlist is centered on high-energy Japanese rock and melodic metalcore featuring aggressive guitar arrangements and emotive vocals. Core elements balance loud modern rock production and intricate instrumentation with expressive pop and idol-adjacent melodic structures. Heavy rhythms and melodic climaxes drive the overall aesthetic.

### naive

display_text:

> Japanese Alternative Idol & Dark Rock
> Core focus on TOKYO TEFUTEFU & Not Secured,Loose Ends
> Melodic metal, J-rock, and emotive Japanese soundtracks

recommendation_brief:

> Focus on Japanese alternative rock, alt-idol groups, and symphonic or melodic metal with dramatic, emotional vocal delivery. Recommend artists that bridge loud rock/post-hardcore instrumentation with catchy J-pop and anime-influenced songwriting.
