# Q7 popularity: Sonora vs LLM alone

reference: 996 of 1000 reference artists have Last.fm listeners; percentile = midpoint rank of the track's artist listeners in that distribution. Per track, repeats count.
LLM-only rows: 57, short answers: 0, errors: Counter()

| side | rep | tracks | median percentile | share in top 10% | artists unknown to Last.fm |
|---|---|---|---|---|---|
| sonora | 1 | 100 | 41.2 | 4.0% | 0 |
| sonora | 2 | 85 | 46.0 | 5.9% | 0 |
| sonora | 3 | 100 | 42.0 | 4.0% | 0 |
| llm_only | 1 | 100 | 42.0 | 3.0% | 0 |
| llm_only | 2 | 85 | 46.6 | 2.4% | 0 |
| llm_only | 3 | 100 | 41.2 | 2.0% | 2 |

| side | pooled median | pooled top 10% | resolved tracks | unknown artists |
|---|---|---|---|---|
| sonora | 41.2 | 4.6% | 285 | 0 |
| llm_only | 44.4 | 2.5% | 283 | 2 |

unknown to Last.fm (sonora): []

unknown to Last.fm (llm_only): [('ELFENSJiL', 1), ('öo (ofulover)', 1)]

reading: no clear difference. sonora's pooled median is 3 points lower (41.2 vs 44.4) but its top 10% share is higher (4.6% vs 2.5%); per-rep medians overlap (sonora 41.2 to 46.0, llm-only 41.2 to 46.6).
both sides sit below the reference median, since the profile itself points at niche japanese and metal artists.
popularity source: Last.fm artist.getinfo listeners (autocorrect on); reference artists looked up by mbid, falling back to name. rows paired with the 57 counted Q2 rows.

## web side (gemini 3.8 flash via Google Antigravity, 1 run)

full detail in web_report.md (script: web/score.py). sonora and llm_only here are rep 1 only, degraded rows excluded; web had 1 fresh chat per prompt, possibly with web/tools. all 20 requests compared. r12 and r13 answers were corrected by the owner after the first pass.

| side (20 requests) | tracks | median percentile | share in top 10% | unknown artists |
|---|---|---|---|---|
| sonora | 100 | 41.2 | 4.0% | 0 |
| llm_only | 100 | 42.0 | 3.0% | 0 |
| web | 100 | 41.2 | 2.0% | 2 |

web track existence: 90 of 100 found by Last.fm track.getinfo, 10 not found on Last.fm or Deezer (likely invented or misspelled). paired web minus sonora per request: web higher in 7, lower in 12, tie 1, median -1.7.

reading: same popularity level on all three sides; the web chat did not push toward more popular artists. the per request spread (-33 to +23) dwarfs the side differences, so with 1 run no ordering holds. web invents about 1 track in 10, while every sonora track is catalog verified.
