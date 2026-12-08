counted rows: 57 of 60 (degraded rows excluded)

# Q2 catalog resolution

runs: 57 (requests x reps); errors: 0; non-recommend plans: 0; runs delivering nothing: 0

| check | result | threshold |
|---|---|---|
| delivered tracks resolved in a catalog | 285/285 = 100.0% | 100% |
| proposals resolved without rule violation | 1274/1628 = 78.3% | >=70% |
| proposer finish_reason=length | 0 of 57 calls | report |

## proposal fates

| fate | count | share |
|---|---|---|
| resolved_not_selected | 989 | 60.7% |
| no_strict_match | 353 | 21.7% |
| delivered | 285 | 17.5% |
| search_error | 1 | 0.1% |
| proposer_blocklisted | 0 | 0.0% |
| proposer_malformed | 0 | 0.0% |

## per rep

| rep | proposals resolved | delivered |
|---|---|---|
| 1 | 459/577 = 79.5% | 100 |
| 2 | 362/466 = 77.7% | 85 |
| 3 | 453/585 = 77.4% | 100 |

## per request (all reps)

| request | plan genres / countries / seeds | proposals resolved | delivered |
|---|---|---|---|
| r01 | ['Japanese rock'] / ['Japan'] / [] | 72/90 = 80.0% | [5, 5, 5] |
| r02 | ['j-pop'] / ['Japan'] / [] | 76/90 = 84.4% | [5, 5, 5] |
| r03 | ['symphonic metal'] / [] / [] | 43/60 = 71.7% | [5, 5] |
| r04 | ['gothic metal'] / [] / [] | 65/90 = 72.2% | [5, 5, 5] |
| r05 | ['melodic death metal'] / [] / [] | 40/55 = 72.7% | [5, 5] |
| r06 | ['doujin'] / ['Japan'] / [] | 34/90 = 37.8% | [5, 5, 5] |
| r07 | [] / [] / ['Ling tosite sigure'] | 54/89 = 60.7% | [5, 5, 5] |
| r08 | [] / [] / ['Band-Maid'] | 80/90 = 88.9% | [5, 5, 5] |
| r09 | [] / [] / ['Nightwish'] | 71/76 = 93.4% | [5, 5, 5] |
| r10 | [] / [] / ['Imperial Circus Dead Decadence'] | 47/78 = 60.3% | [5, 5, 5] |
| r11 | [] / [] / ['BABYMETAL'] | 68/83 = 81.9% | [5, 5, 5] |
| r12 | [] / [] / [] | 69/90 = 76.7% | [5, 5, 5] |
| r13 | ['melancholic'] / [] / [] | 53/86 = 61.6% | [5, 5, 5] |
| r14 | [] / [] / [] | 48/60 = 80.0% | [5, 5] |
| r15 | ['orquestral'] / [] / [] | 62/86 = 72.1% | [5, 5, 5] |
| r16 | [] / [] / [] | 74/75 = 98.7% | [5, 5, 5] |
| r17 | [] / [] / [] | 69/70 = 98.6% | [5, 5, 5] |
| r18 | ['metal'] / ['Finland'] / [] | 87/90 = 96.7% | [5, 5, 5] |
| r19 | ['rock brasileiro pesado'] / [] / [] | 83/90 = 92.2% | [5, 5, 5] |
| r20 | ['rock'] / ['Japan'] / [] | 79/90 = 87.8% | [5, 5, 5] |

time per turn: median 20s, total 19 min; proposer tokens 170347

## provider health

failure log lines per provider, all rows: {'lastfm': 5, 'spotify': 1036}

| rows | n | proposals resolved | fates | delivered by catalog |
|---|---|---|---|---|
| clean | 22 | 508/637 = 79.7% | {'resolved_not_selected': 398, 'delivered': 110, 'no_strict_match': 129} | {'spotify': 97, 'deezer': 9, 'youtube': 2, 'itunes': 2} |
| spotify 429 only | 35 | 766/991 = 77.3% | {'resolved_not_selected': 591, 'no_strict_match': 224, 'delivered': 175, 'search_error': 1} | {'spotify': 1, 'deezer': 147, 'youtube': 4, 'itunes': 23} |
| degraded (other provider failed) | 3 | 65/85 = 76.5% | {'delivered': 15, 'resolved_not_selected': 50, 'no_strict_match': 20} | {'spotify': 4, 'itunes': 1, 'deezer': 10} |

## hand check (see hand_check.md)

86/100 correct, target >=80%: PASS. all 14 misses are the right song in a live, remix or acoustic version; no wrong song or artist.
split by provider health: rows before spotify throttling 36/38 = 94.7%; spotify-429 rows 50/62 = 80.6% (12 of 14 misses were deezer picks there).

run notes: planner route vercel (google/gemini-2.5-flash-lite) for every row, no planner fallback seen. proposer gemini-3.8-flash primary on every row, no fallback, no 429.
the route ran without a configured persistence outbox, so nothing persisted between turns (each turn saw the owner's real blocklist) and the planner's recent-recommendation pool was withheld (fresh chat per turn, so empty anyway).
