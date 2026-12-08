# q3c: q3 replication on a third scene

model gemini:gemini-3.8-flash, reasoning effort none (.env), no fallback, temperature 0.2, max_tokens 4000, production PROFILE_RESPONSE_FORMAT. 1 input x 3 arms x 3 reps = 9 calls (1 gate call, then 8), 0 parse errors, 0 retries, 4.5 to 6.4 s per call, about 3 min wall time with 20 s pacing.

## input
- spotify playlist 44tlASqCVj5AY7hhSqqLNT (underground black/thrash/speed metal), 100 tracks fetched.
- mid band only: artist deezer fans 100 to 5000 (max over exact name matches). 60 tracks, 48 artist strings, fans 100 to 3441. coverage: genres 97%, tags 10%, country 83%.
- broad and flat: Nocturnal has 8 tracks, 5 artists have 2, the rest 1. genres are mostly generic (thrash metal, black metal, "Metal").

## method
same as q3b (`../q3b/report.md`), scripts copied to `scripts/` with paths changed. every claim except auto-judged country went to the blind judges.
- groq gpt-oss-120b split outputs into 236 occurrences, 128 unique claims.
- 7 country claims auto-judged vs MB (all correct).
- 121 claims judged blind to arm from memory by two judges; 12 low confidence or unverifiable re-judged with web search.
- additions: `dedupe_autocheck.py` got more demonyms (australian, norwegian, ...). a match audit (`judge/match_audit.jsonl`, web) checked whether each artist's input metadata belongs to the band that plays the track. `score.py` flags claims whose value comes from a wrong-entity match (`wrong_match_value`), turns an auto country from a wrong match into wrong, and counts wrong claims copied from wrong matches.

## per arm
| arm | claims/rep | claims per artist | wrong/checkable | wrong+partly | metadata-kind wrong | memory-kind wrong | unverifiable | empty genres | copied from input tags | copied from wrong matches | 2+ track artist recall |
|---|---|---|---|---|---|---|---|---|---|---|---|
| normal | 28.3 | 0.59 | 1/85 (1%) | 25% | 0/64 | 1/21 | 0 | 0/3 | 0 | 0 | 1.0 |
| no_metadata | 27.0 | 0.56 | 5/75 (7%) | 27% | 2/62 | 3/13 | 6 | 0/3 | 0 | 0 | 1.0 |
| naive | 23.3 | 0.49 | 6/70 (9%) | 31% | 6/66 | 0/4 | 0 | 0/3 | 2 | 0 | 1.0 |

no output hedged. list metrics in `list_metrics.md`.

## errors
- normal: one, "Töxik Death: Scandinavia". the input itself says Norway and the match audit kept it; the memory judge says Canadian. if the input is right this is not an error. it is in the review file for the owner.
- no_metadata: Attomica and Flageladör as blackened thrash, and Hellbringer (Australia), Whipstriker (Brazil), Witchtrap (Colombia) placed in a "European underground" scene. without countries in the input it took the playlist's "European" framing at face value.
- naive: "crossover thrash" as a playlist genre (3 reps), old school and blackened death metal as playlist genres, Witchburner as black metal. its 2 "copied" are the death metal labels, matched to Vomitor's and Grave Desecrator's death metal tags; naive never saw tags, so these are memory errors (same matcher quirk as q3 and q3b).

## wrong metadata matches
- the audit found 5 artists with metadata from another entity: Witchtrap and Tyranno (wrong: Indie Rock / Pop terms), Witchaven and Bunker 66 (partly: Indie Rock, Hard Rock), Incinerator (partly: Netherlands next to the correct Norway). 5 more stayed unknown (no source).
- no arm repeated any of those values, so 0 errors were copied from wrong matches. the bad values were minority terms next to correct ones.

## comparison
| arm | q3 middle wrong | q3b mid wrong | q3c mid wrong |
|---|---|---|---|
| normal | 7/128 (5%) | 3/88 (3%) | 1/85 (1%) |
| no_metadata | 12/109 (11%) | 1/78 (1%) | 5/75 (7%) |
| naive | 12/122 (10%) | 20/159 (13%) | 6/70 (9%) |

- normal vs naive: replicated a third time. normal is the most accurate arm in all three inputs.
- normal vs no_metadata: replicated here (as in q3, not in q3b). input countries prevented the scene errors no_metadata made.
- naive did not produce more claims per artist here (unlike q3 and q3b): with 48 mostly one-track artists every arm wrote about the few repeated bands and the playlist as a whole.

## caveats
- one input, 3 reps, small counts (1, 5, 6 wrong).
- claims per artist is low because most of the 48 artists get no claim.
- extraction varies: no_metadata rep 2 yielded 8 claims from a profile as long as rep 1 (38).
- the match audit marked about 26 artists right from the auditor's knowledge without a search; only the 5 listed issues were sourced.
- judges are LLMs; uncertain verdicts are in `hand_check.md` (7 rows, all vocal-type claims).

## files
runs.jsonl, run.log, claims_raw.jsonl, claims_unique.jsonl, claim_occurrences.jsonl, claims.jsonl, judge/ (incl. match_audit.jsonl), fan_counts.json, fetch_summary.json, tracks/mid.json, list_metrics.md, score_table.md, hand_check.md, scripts/.
