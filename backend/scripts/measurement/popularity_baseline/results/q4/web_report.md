# Q7 web side: gemini via Antigravity vs Sonora vs LLM API

model shown line: 'Gemini 3.8 Flash via Google Antigravity'. source: Google Antigravity agent IDE, may have used web/tools; one fresh chat per prompt, 1 run.
requests in file: 20; answer problems: none
sonora and llm_only use rep 1 only (web has 1 run); degraded sonora rows excluded as in report.md; rep1 rows missing for: none

## all available requests per side

| side | requests | tracks | median percentile | share in top 10% | unknown artists |
|---|---|---|---|---|---|
| sonora | 20 | 100 | 41.2 | 4.0% | 0  |
| llm_only | 20 | 100 | 42.0 | 3.0% | 0  |
| web | 20 | 100 | 41.2 | 2.0% | 2 [('ELFENSJiON', 1), ('TRIDNT', 1)] |

## common requests only (20: all three sides have a row)

| side | tracks | median percentile | share in top 10% | unknown artists |
|---|---|---|---|---|
| sonora | 100 | 41.2 | 4.0% | 0 |
| llm_only | 100 | 42.0 | 3.0% | 0 |
| web | 100 | 41.2 | 2.0% | 2 |

## track existence (web)

100 tracks checked: Last.fm track.getinfo 90, Deezer search only 0, not found 10
not found (likely invented or misspelled): ['ELFENSJiON - STIGMA', 'Ali Project - Seigetsuki', 'Draw the Emotional - Sadistic Love', 'TRIDNT - Survive', 'Undead Corporation - Chasing the Shadow', 'Thousand Leaves - Lost Garden', 'Broken By The Scream - Gyakuten Complex', 'Yorushika - A Hole Opened in Up My Heart', 'Elfensjón - Tsumi no Inori', 'Torture Squad - No Fear']

## paired per request (median percentile, rep 1)

| request | sonora | llm_only | web | web minus sonora |
|---|---|---|---|---|
| r01 | 50.2 | 41.2 | 41.2 | -9.0 |
| r02 | 70.6 | 70.6 | 66.4 | -4.2 |
| r03 | 20.9 | 28.0 | 36.3 | 15.4 |
| r04 | 68.2 | 46.1 | 65.8 | -2.4 |
| r05 | 62.1 | 29.1 | 29.1 | -33.0 |
| r06 | 32.9 | 26.9 | 26.9 | -6.0 |
| r07 | 41.0 | 46.6 | 40.0 | -1.0 |
| r08 | 25.3 | 31.1 | 31.3 | 6.0 |
| r09 | 33.2 | 34.4 | 50.9 | 17.7 |
| r10 | 40.0 | 39.8 | 30.2 | -9.7 |
| r11 | 40.0 | 41.2 | 32.9 | -7.0 |
| r12 | 41.2 | 40.0 | 41.2 | 0.0 |
| r13 | 41.2 | 50.9 | 44.4 | 3.2 |
| r14 | 33.4 | 42.9 | 56.1 | 22.7 |
| r15 | 35.0 | 48.4 | 41.2 | 6.1 |
| r16 | 82.7 | 82.7 | 77.1 | -5.6 |
| r17 | 88.5 | 66.4 | 61.7 | -26.7 |
| r18 | 62.1 | 77.4 | 84.2 | 22.1 |
| r19 | 65.7 | 54.2 | 33.4 | -32.2 |
| r20 | 32.2 | 31.4 | 31.4 | -0.8 |

paired: 20 requests, web higher in 7, lower in 12, median difference -1.7
