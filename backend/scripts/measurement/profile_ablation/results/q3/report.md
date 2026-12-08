# q3: does the profile design reduce wrong claims?

model gemini:gemini-3.8-flash (reasoning effort none from .env), no fallback, temperature 0.2, max_tokens 4000, production PROFILE_RESPONSE_FORMAT. 4 inputs x 3 arms x 3 reps = 36 calls, 0 parse errors.

## inputs
- whole: spotify playlist 64XqTLHLOElgLFUBGG894s, 99 deduped tracks. enrichment coverage: genres 69%, tags 57%, country 62%.
- slices: artists ranked by deezer nb_fan (max over exact name matches; MAZE forced to its japanese page, 7 fans). popular 25 tracks (2.7k to 253k fans), middle 25 (112 to 1.3k), obscure 25 (0 to 44). the obscure slice is 17 TOKYO TEFUTEFU tracks plus 6 other artists. its genre coverage is 32%, its tag coverage 88%.
- owner seen_tracks: skipped. all 98 rows are the same playlist import, so it would duplicate `whole` without albums.

## arms
1. normal: the production prompt and track lines.
2. no_metadata: the track lines keep only title, artist and album. two production sentences are reworded:
   - `- genres: terms clearly represented by 2+ tracks through [genres: ...] or [tags: ...]; an empty list is better than a guess.` became `- genres: terms clearly represented by 2+ tracks, judged from your own knowledge of the artists and songs; an empty list is better than a guess.`
   - `- instruments: [instruments: ...] fields and clearly evident instrumentation on 2+ tracks.` became `- instruments: clearly evident instrumentation on 2+ tracks, judged from your own knowledge of the artists and songs.`
   - the other grounding rules stay as shipped, including the country, nationality and inference-labelling rules.
3. naive: no metadata and the same JSON contract and vocabularies. it has no grounding, anti-invention or scene rules. the prompt text is `NAIVE_SYSTEM_PROMPT` in `backend/scripts/measurement/profile_ablation/arms.py`.

## scoring
- groq gpt-oss-120b split every output into claims of the form subject, attribute, value. the fields were profile_text, display_text, recommendation_brief, genres and instruments.
- this produced 1383 occurrences, deduped within each output. they reduce to 500 unique claims.
- country claims with an MB artist country were auto-judged: 12 claims.
- the other 488 claims were judged blind to arm in two passes:
  - five judges worked from memory.
  - 97 claims that pass left low confidence or unverifiable were then re-judged with web search.
- playlist-level claims (subject "playlist") were then re-judged once per slice, against only the 25 tracks that slice's model received (prompt in `shadow_slice_rejudge/prompt.md`, verdicts in `judge/slice_verdicts.jsonl`). 154 claim and slice pairs, 23 verdicts changed, none in `whole`. this replaces the earlier single playlist-wide verdict, which judged slice claims against the full 99-track playlist.
- checkable means correct, wrong or partly. unverifiable claims are excluded from the rates.
- a claim is "copied from input tags" when it was judged wrong but an input genre or tag for that artist matched it. only the normal arm received those tags.

## per arm x slice
| slice | arm | claims/rep | claims per artist | wrong/checkable | wrong+partly | metadata-kind wrong | memory-kind wrong | hedged | unverifiable | empty genres | copied from input tags |
|---|---|---|---|---|---|---|---|---|---|---|---|
| whole | normal | 48.7 | 1.04 | 5/141 (4%) | 23% | 4/133 (3%) | 1/8 (12%) | 0% | 5 | 0/3 | 2 |
| whole | no_metadata | 36.3 | 0.77 | 6/108 (6%) | 20% | 6/101 (6%) | 0/7 (0%) | 0% | 1 | 0/3 | 3 |
| whole | naive | 36.3 | 0.77 | 7/109 (6%) | 22% | 6/100 (6%) | 1/9 (11%) | 0% | 0 | 0/3 | 1 |
| popular | normal | 55.3 | 4.26 | 2/163 (1%) | 17% | 2/161 (1%) | 0/2 (0%) | 0% | 3 | 0/3 | 0 |
| popular | no_metadata | 39.3 | 3.03 | 1/117 (1%) | 9% | 1/115 (1%) | 0/2 (0%) | 0% | 1 | 0/3 | 0 |
| popular | naive | 32.3 | 2.49 | 4/96 (4%) | 21% | 4/95 (4%) | 0/1 (0%) | 0% | 1 | 0/3 | 1 |
| middle | normal | 43.7 | 2.57 | 7/128 (5%) | 19% | 7/118 (6%) | 0/10 (0%) | 0% | 3 | 0/3 | 3 |
| middle | no_metadata | 37.0 | 2.18 | 12/109 (11%) | 22% | 12/102 (12%) | 0/7 (0%) | 0% | 2 | 0/3 | 2 |
| middle | naive | 40.7 | 2.39 | 12/122 (10%) | 19% | 11/89 (12%) | 1/33 (3%) | 0% | 0 | 0/3 | 3 |
| obscure | normal | 25.3 | 3.62 | 0/64 (0%) | 8% | 0/62 (0%) | 0/2 (0%) | 0% | 12 | 0/3 | 0 |
| obscure | no_metadata | 26.3 | 3.76 | 3/77 (4%) | 13% | 3/76 (4%) | 0/1 (0%) | 0% | 2 | 0/3 | 0 |
| obscure | naive | 39.7 | 5.67 | 6/116 (5%) | 25% | 6/114 (5%) | 0/2 (0%) | 0% | 3 | 0/3 | 3 |

pooled over all inputs (claim occurrences):

| arm | claims | wrong/checkable | wrong+partly | unverifiable |
|---|---|---|---|---|
| normal | 519 | 14/496 (2.8%) | 89/496 (18%) | 23 |
| no_metadata | 417 | 22/411 (5.4%) | 66/411 (16%) | 6 |
| naive | 447 | 29/443 (6.5%) | 96/443 (22%) | 4 |

## findings
- pooled wrong rates: normal 2.8%, no_metadata 5.4%, naive 6.5%. instrument claims were rejudged by audible instrumentation, which cleared normal's TK drums/violin errors. with 3 reps and 14 to 25 wrong occurrences per arm, these gaps are still small.
- obscure slice:
  - normal had 0 wrong out of 64 checkable, no_metadata 3 of 77, naive 6 of 116. the naive rise comes from playlist-level genre claims such as screamo that no artist in the slice fits.
  - normal also left 12 claims unverifiable. those are mostly guesses about 暁 and zts that came from tags.
  - naive produced 57% more claims per artist than normal (5.67 vs 3.62) with a higher wrong rate (5% vs 0%).
- where normal made errors, its tags were often the cause. 4 of its 15 unique wrong claims match an input tag:
  - Ave Mujica: death metal, extreme metal and power metal.
  - MyGO!!!!!: melodic hardcore.
  - errors from memory are the other kind. without metadata the model mislabels mid-popularity metal bands from memory: UROBOROS, HAGANE and TEARS OF TRAGEDY as post-hardcore or screamo, and Foreground Eclipse as symphonic or power metal.
- wrong+partly pooled: normal 18%, no_metadata 16%, naive 22%. tags still push normal toward broad or stretched labels such as j-pop for TOKYO TEFUTEFU, but naive now has the highest combined share, driven by the obscure slice (25%).
- no output hedged. the inference-labelling rule ("appears to lean toward ...") was never followed in any arm.
- no output had an empty genres list. list metrics are in `list_metrics.md`. the main difference there is artists_core: naive drops 2+ track artists on the whole playlist (recall 0.53).

## caveats
- this is one playlist, so the result is not general.
- the judges are LLMs and some verdicts are low confidence. the most important ones are in `hand_check.md`.
- an LLM did the claim splitting, so granularity varies by output.
- the genre partly/wrong line is a judgment call.

## files
runs.jsonl (raw), claims_raw.jsonl, claims_unique.jsonl, claim_occurrences.jsonl, claims.jsonl (final verdicts), judge/ (batches and verdicts), fan_counts.json, list_metrics.md, scripts/ (prepare_inputs, extract_claims, dedupe_autocheck, score).
