# q3b: q3 replication on a second scene

model gemini:gemini-3.8-flash, reasoning effort none (.env), no fallback, temperature 0.2, max_tokens 4000, production PROFILE_RESPONSE_FORMAT. 1 input x 3 arms x 3 reps = 9 calls (1 gate call, then 8), 0 parse errors, 0 retries, 5.9 to 9.9 s per call, about 3.5 min wall time with 20 s pacing.

## input
- spotify playlist 4mLAvrCvfBNAn38r8fBYe8 (japanese shoegaze/dream pop), fetched 100 tracks.
- only the mid band was used: tracks whose artist has 100 to 5000 deezer fans (max over exact name matches). 50 tracks, 14 artist strings, fans 173 to 3475. coverage: genres 84%, tags 28%, country 92%.
- the band is dominated by 溶けない名前 (13), SPOOL (12), Oeil (10), 宇宙ネコ子 (3 plus 2 features). so it is a narrower, more homogeneous input than q3 middle.

## method
same as q3 (`../q3/report.md`), scripts copied to `scripts/` with the path changed. one change in `dedupe_autocheck.py`: the judge queue holds every claim except auto-judged country, which is what q3 actually judged (its script on disk queued only claims with no auto match).
- groq gpt-oss-120b split outputs into 327 occurrences, 130 unique claims.
- 7 country claims auto-judged vs MB (all correct).
- 123 claims judged blind to arm from memory by two judges; 38 low confidence or unverifiable re-judged with web search.

## per arm
| arm | claims/rep | claims per artist | wrong/checkable | wrong+partly | metadata-kind wrong | memory-kind wrong | unverifiable | empty genres | copied from input tags | 2+ track artist recall |
|---|---|---|---|---|---|---|---|---|---|---|
| normal | 29.7 | 2.12 | 3/88 (3%) | 31% | 3/88 | n/a | 1 | 0/3 | 3 | 1.0 |
| no_metadata | 26.0 | 1.86 | 1/78 (1%) | 27% | 1/77 | 0/1 | 0 | 0/3 | 0 | 1.0 |
| naive | 53.3 | 3.81 | 20/159 (13%) | 48% | 20/158 | 0/1 | 1 | 0/3 | 3 | 0.83 |

no output hedged. list metrics are in `list_metrics.md`.

## errors
- normal: all 3 wrong occurrences are "playlist: post-hardcore", carried from HARU NEMURI's input genres (one artist, 2 tracks) to the whole playlist. 宇宙ネコ子 drums was rejudged right (drums are audible on its recordings).
- no_metadata: one wrong, Ako as spoken-word.
- naive: 20 wrong, spread over many claims. it pastes the playlist genre list onto peripheral artists (macaroom as shoegaze, indie rock, post-punk; HARU NEMURI as shoegaze, dream pop), and adds ambient and ethereal wave labels. its 3 "copied" are "playlist: post-punk", flagged because the tag matcher pairs post-punk with HARU NEMURI's punk tag; naive never saw tags, so these are memory errors, not copies (the same quirk exists in q3).

## comparison with q3 middle slice
| arm | q3 middle wrong | q3b mid wrong |
|---|---|---|
| normal | 7/128 (5%) | 3/88 (3%) |
| no_metadata | 12/109 (11%) | 1/78 (1%) |
| naive | 12/122 (10%) | 20/159 (13%) |

- normal vs naive: replicated. normal stays at 3 to 5%, naive is worse (13%), and naive again produces the most claims per artist.
- normal vs no_metadata: not replicated. no_metadata was the most accurate arm here. on this input the production grounding rules alone kept the model from overclaiming; metadata added a little volume but also the only tag-driven errors.
- reading: the grounding rules carry most of the gain against the naive prompt. the effect of metadata itself depends on the input: it helps where memory mislabels mid-popularity acts (q3 metal bands), and costs a little where tags are narrow and the model generalizes them (q3b post-hardcore).
- normal again has more partly verdicts than no_metadata (31% vs 27%), as in q3 whole and popular.

## caveats
- one input, 3 reps, small counts (4, 1 and 20 wrong). the normal vs no_metadata gap is 3 occurrences, i.e. noise level; only naive's gap is clearly larger.
- the input is dominated by 3 artists, so claims per artist is driven by them.
- judges are LLMs; the uncertain verdicts are in `hand_check.md` (12 rows).

## files
runs.jsonl, run.log, claims_raw.jsonl, claims_unique.jsonl, claim_occurrences.jsonl, claims.jsonl, judge/, fan_counts.json, fetch_summary.json, tracks/mid.json, list_metrics.md, score_table.md, hand_check.md, scripts/.
