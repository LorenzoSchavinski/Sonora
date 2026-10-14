# Q1: planner action and flag accuracy

Planner as configured: vercel:google/gemini-2.5-flash-lite. One primary call per row, no retry or fallback;
a parse failure counts as a failed call.

## Cases

36 cases (19 pt-BR, 17 English).

| expected action | cases |
|---|---|
| (unchecked) | 1 |
| ask_followup | 1 |
| chitchat | 2 |
| recommend | 29 |
| update_profile | 3 |

| flag labelled active | cases |
|---|---|
| similar_to_artists | 2 |
| similar_to_songs | 2 |
| more_by_artist | 4 |
| exclude_artists | 4 |
| exclude_genres | 2 |
| genres_wanted | 9 |
| countries | 2 |
| wants_novelty | 2 |
| wants_fresh | 2 |
| track_feedback | 2 |
| confirms_pending | 1 |

## Result

- calls: 108 (36 cases x 3 reps planned = 108)
- fully correct: 89/108 (82%); threshold 80%: **PASS**
- parse failures: 1/108 (1%)

## Per action (all calls with a checked action)

| expected | correct | got |
|---|---|---|
| ask_followup | 0/3 (0%) | recommend 3 |
| chitchat | 6/6 (100%) | chitchat 6 |
| recommend | 86/87 (99%) | recommend 86, (parse error) 1 |
| update_profile | 9/9 (100%) | update_profile 9 |

## Per flag (parsed calls with checked flags)

| check | labelled active: correct | labelled inactive: stayed off |
|---|---|---|
| similar_to_artists | 6/6 (100%) | 92/98 (94%) |
| similar_to_songs | 6/6 (100%) | 98/98 (100%) |
| more_by_artist | 9/12 (75%) | 92/92 (100%) |
| exclude_artists | 8/11 (73%) | 93/93 (100%) |
| exclude_genres | 6/6 (100%) | 95/98 (97%) |
| genres_wanted | 23/26 (88%) | 78/78 (100%) |
| countries | 6/6 (100%) | 89/98 (91%) |
| wants_novelty | 6/6 (100%) | 97/98 (99%) |
| wants_fresh | 6/6 (100%) | 98/98 (100%) |
| track_feedback | 6/6 (100%) | 101/101 (100%) |
| confirms_pending | 3/3 (100%) | 104/104 (100%) |

## Per case

| case | fully correct |
|---|---|
| base_vague_pt | 3/3 (100%) |
| base_profile_en | 3/3 (100%) |
| similar_artist_pt | 3/3 (100%) |
| similar_artists_en | 3/3 (100%) |
| more_by_pt | 3/3 (100%) |
| more_by_en | 3/3 (100%) |
| song_en | 3/3 (100%) |
| song_pt | 3/3 (100%) |
| genre_preferred_en | 3/3 (100%) |
| genre_exclusive_pt | 3/3 (100%) |
| exclude_genre_pt | 3/3 (100%) |
| exclude_artist_en | 3/3 (100%) |
| exclude_artist_pt | 3/3 (100%) |
| country_pt | 3/3 (100%) |
| country_exclusive_en | 3/3 (100%) |
| novelty_pt | 3/3 (100%) |
| novelty_en | 3/3 (100%) |
| fresh_pt | 2/3 (67%) |
| fresh_en | 3/3 (100%) |
| combined_pt | 0/3 (0%) |
| backref_en | 0/3 (0%) |
| feedback_recommend_pt | 3/3 (100%) |
| conflict_artist_pt | 0/3 (0%) |
| conflict_genre_en | 0/3 (0%) |
| avoid_genre_pt | 0/3 (0%) |
| avoid_artist_en | 3/3 (100%) |
| pending_yes_pt | 3/3 (100%) |
| pending_new_request_en | 3/3 (100%) |
| update_jazz_pt | 3/3 (100%) |
| update_dislike_en | 3/3 (100%) |
| update_artists_pt | 3/3 (100%) |
| chitchat_greeting_pt | 3/3 (100%) |
| chitchat_profile_question_en | 3/3 (100%) |
| chitchat_feedback_only_en | 3/3 (100%) |
| vague_unknown_referent_pt | 3/3 (100%) |
| followup_contradiction_en | 0/3 (0%) |

## Failures

- **combined_pt** rep1 `só j-rock, mas sem Mygo!!!!!` (failed: countries)
  - expected: action=recommend, genres_wanted={"values": ["j-rock"], "exclusive": true}, exclude_artists=["Mygo!!!!!"]
  - got: action=recommend, exclude_artists=["Mygo!!!!!."], genres_wanted={"values": ["j-rock"], "exclusive": true}, countries={"values": ["Japan"], "exclusive": false}
- **backref_en** rep1 `more like that` (failed: similar_to_artists, countries)
  - expected: action=recommend, genres_wanted={"values": ["symphonic metal"], "exclusive": false}
  - got: action=recommend, similar_to_artists=["Ave Mujica", "Imperial Circus Dead Decadence"], genres_wanted={"values": ["symphonic metal"], "exclusive": false}, countries={"values": ["Japan"], "exclusive": false}
- **conflict_artist_pt** rep1 `me manda umas do Ado, mas sem Ado` (failed: similar_to_artists, more_by_artist, exclude_artists)
  - expected: action=recommend, more_by_artist="Ado", exclude_artists=["Ado"]
  - got: action=recommend, similar_to_artists=["Ado"]
- **conflict_genre_en** rep1 `recommend me some j-pop songs but no j-pop` (failed: countries)
  - expected: action=recommend, genres_wanted={"values": ["j-pop"], "exclusive": false}, exclude_genres=["j-pop"]
  - got: action=recommend, exclude_genres=["j-pop"], genres_wanted={"values": ["j-pop"], "exclusive": false}, countries={"values": ["Japan"], "exclusive": false}
- **avoid_genre_pt** rep1 `manda um reggae aí pra relaxar` (failed: exclude_genres, genres_wanted)
  - expected: action=recommend, genres_wanted={"values": ["reggae"], "exclusive": false}
  - got: action=recommend, exclude_genres=["reggae"]
- **followup_contradiction_en** rep1 `give me songs I already know by heart but have never heard before` (failed: action)
  - expected: action=ask_followup
  - got: action=recommend
- **fresh_pt** rep2 `muda um pouco, não quero esses de novo` (failed: countries)
  - expected: action=recommend, wants_fresh=true
  - got: action=recommend, countries={"values": ["Japan"], "exclusive": false}, wants_fresh=true
- **combined_pt** rep2 `só j-rock, mas sem Mygo!!!!!` (failed: parse)
  - expected: action=recommend, genres_wanted={"values": ["j-rock"], "exclusive": true}, exclude_artists=["Mygo!!!!!"]
  - got: parse error: planner output has unexpected fields: countries, exclude_genres, genres_wanted, wants_fresh, wants_novelty
- **backref_en** rep2 `more like that` (failed: similar_to_artists, countries)
  - expected: action=recommend, genres_wanted={"values": ["symphonic metal"], "exclusive": false}
  - got: action=recommend, similar_to_artists=["Ave Mujica", "Imperial Circus Dead Decadence"], genres_wanted={"values": ["symphonic metal"], "exclusive": false}, countries={"values": ["Japan"], "exclusive": false}
- **conflict_artist_pt** rep2 `me manda umas do Ado, mas sem Ado` (failed: similar_to_artists, more_by_artist, exclude_artists)
  - expected: action=recommend, more_by_artist="Ado", exclude_artists=["Ado"]
  - got: action=recommend, similar_to_artists=["Ado"]
- **conflict_genre_en** rep2 `recommend me some j-pop songs but no j-pop` (failed: countries)
  - expected: action=recommend, genres_wanted={"values": ["j-pop"], "exclusive": false}, exclude_genres=["j-pop"]
  - got: action=recommend, exclude_genres=["j-pop"], genres_wanted={"values": ["j-pop"], "exclusive": false}, countries={"values": ["Japan"], "exclusive": false}
- **avoid_genre_pt** rep2 `manda um reggae aí pra relaxar` (failed: exclude_genres, genres_wanted)
  - expected: action=recommend, genres_wanted={"values": ["reggae"], "exclusive": false}
  - got: action=recommend, exclude_genres=["reggae"]
- **followup_contradiction_en** rep2 `give me songs I already know by heart but have never heard before` (failed: action)
  - expected: action=ask_followup
  - got: action=recommend
- **combined_pt** rep3 `só j-rock, mas sem Mygo!!!!!` (failed: countries)
  - expected: action=recommend, genres_wanted={"values": ["j-rock"], "exclusive": true}, exclude_artists=["Mygo!!!!!"]
  - got: action=recommend, exclude_artists=["Mygo!!!!!."], genres_wanted={"values": ["j-rock"], "exclusive": true}, countries={"values": ["Japan"], "exclusive": false}
- **backref_en** rep3 `more like that` (failed: similar_to_artists, countries)
  - expected: action=recommend, genres_wanted={"values": ["symphonic metal"], "exclusive": false}
  - got: action=recommend, similar_to_artists=["Ave Mujica", "Imperial Circus Dead Decadence"], genres_wanted={"values": ["symphonic metal"], "exclusive": false}, countries={"values": ["Japan"], "exclusive": false}
- **conflict_artist_pt** rep3 `me manda umas do Ado, mas sem Ado` (failed: similar_to_artists, more_by_artist, exclude_artists)
  - expected: action=recommend, more_by_artist="Ado", exclude_artists=["Ado"]
  - got: action=recommend, similar_to_artists=["Ado"]
- **conflict_genre_en** rep3 `recommend me some j-pop songs but no j-pop` (failed: countries)
  - expected: action=recommend, genres_wanted={"values": ["j-pop"], "exclusive": false}, exclude_genres=["j-pop"]
  - got: action=recommend, exclude_genres=["j-pop"], genres_wanted={"values": ["j-pop"], "exclusive": false}, countries={"values": ["Japan"], "exclusive": false}
- **avoid_genre_pt** rep3 `manda um reggae aí pra relaxar` (failed: exclude_genres, genres_wanted)
  - expected: action=recommend, genres_wanted={"values": ["reggae"], "exclusive": false}
  - got: action=recommend, exclude_genres=["reggae"]
- **followup_contradiction_en** rep3 `give me songs I already know by heart but have never heard before` (failed: action, wants_novelty)
  - expected: action=ask_followup
  - got: action=recommend, wants_novelty=true

## Cost and time

- latency per call: p50 1.36s, max 8.20s, total 151s
- tokens: 491215 prompt, 13521 completion
- estimated cost: $0.0545 at $0.1/M prompt, $0.4/M completion
