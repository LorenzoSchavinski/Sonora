# q3, q3b and q3c owner review

- fill the last column (owner verdict) with right / wrong / partly / unsure. leave blank to accept the judge's call.
- right = claim is correct, unsure = exclude from rates. rows tagged [hand check] were low confidence or unverifiable in hand_check.md.
- then run `python q3_rescore.py` from this folder to recompute the per-arm tables.

row counts: q3 wrong 49, q3 partly 113, q3 hand check, judge unverifiable 12, q3b wrong 21, q3b partly 46, q3b hand check, judge unverifiable 1, q3c wrong 10, q3c partly 33, q3c hand check, judge unverifiable 6

arms column: occurrences per arm, then per input in brackets. rows sorted by total occurrences.

## q3 1. wrong (49)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3:c0033 | TK from Ling tosite sigure | instrument = cello | wrong [rejudged: wrong -> partly] | strings/drums played by others, not tk | normal 5 (popular 3, whole 2) | |
| q3:c0031 | TK from Ling tosite sigure | instrument = drums | wrong [rejudged: wrong -> right] | strings/drums played by others, not tk | normal 4 (popular 2, whole 2) | |
| q3:c0058 | Foreground Eclipse | genre = symphonic metal | wrong | not symphonic metal | no_metadata 2 (whole 2); naive 2 (middle 1, whole 1) | |
| q3:c0073 | playlist | instrument = double bass | wrong | no double bass evident | naive 4 (popular 1, whole 3) | |
| q3:c0162 | Ave Mujica | genre = power metal | wrong | Ave Mujica is gothic/symphonic metal, not power metal (https://en.wikipedia.org/wiki/Ave_Mujica) | normal 2 (middle 2); no_metadata 1 (middle 1) | |
| q3:c0185 | UROBOROS | genre = symphonic metal | wrong | UROBOROS listed as visual kei rock band (https://en.wikipedia.org/wiki/Uroboros_(band)) | no_metadata 2 (middle 2); naive 1 (middle 1) | |
| q3:c0186 | UROBOROS | genre = power metal | wrong | UROBOROS listed as visual kei rock band (https://en.wikipedia.org/wiki/Uroboros_(band)) | no_metadata 2 (middle 2); naive 1 (middle 1) | |
| q3:c0011 | playlist | genre = screamo | wrong [rejudged slice: obscure correct -> wrong] | obscure: no screamo act in slice | naive 3 (obscure 3) | |
| q3:c0034 | TK from Ling tosite sigure | instrument = violin | wrong [rejudged: wrong -> right] | strings/drums played by others, not tk | normal 2 (popular 1, whole 1) | |
| q3:c0159 | HAGANE | genre = gothic metal | wrong | HAGANE is heavy/speed metal, not gothic (https://en.wikipedia.org/wiki/Hagane_(band)) | normal 2 (middle 2) | |
| q3:c0204 | Foreground Eclipse | genre = power metal | wrong | not power metal | no_metadata 1 (middle 1); naive 1 (middle 1) | |
| q3:c0296 | Hoshimachi Suisei | genre = vocaloid | wrong | human singer, not vocaloid | normal 1 (popular 1); no_metadata 1 (popular 1) | |
| q3:c0342 | TEARS OF TRAGEDY | genre = post-hardcore | wrong | not post-hardcore or screamo | no_metadata 1 (middle 1); naive 1 (middle 1) | |
| q3:c0343 | HAGANE | genre = post-hardcore | wrong | Heavy/power metal all-female band, not post-hardcore. (https://en.wikipedia.org/wiki/Hagane_(band)) | no_metadata 1 (middle 1); naive 1 (middle 1) | |
| q3:c0085 | Tsukuyomi | scene = VTuber | wrong | 月詠み is a Vocaloid producer's unit, not a VTuber (https://realsound.jp/2021/08/post-846367.html) | naive 1 (whole 1) | |
| q3:c0094 | Kano | genre = idol pop | wrong | Kano is utaite/anison singer-songwriter, not idol pop (https://en.wikipedia.org/wiki/Kano_(Japanese_musician)) | normal 1 (popular 1) | |
| q3:c0144 | Hoshimachi Suisei | instrument = vocaloid | wrong | real human voice | naive 1 (popular 1) | |
| q3:c0147 | Kano | genre = j-rock | wrong | Kano is anison/pop singer; no J-rock sourcing (https://en.wikipedia.org/wiki/Kano_(Japanese_musician)) | naive 1 (popular 1) | |
| q3:c0153 | MyGO!!!!! | genre = symphonic rock | wrong | no symphonic elements | normal 1 (middle 1) | |
| q3:c0157 | 眩暈SIREN | genre = screamo | wrong | Described as melodic J-rock band, not screamo (https://jpop.fandom.com/wiki/MEMAI_SIREN) | normal 1 (middle 1) | |
| q3:c0206 | HAGANE | instrument = violin | wrong | Lineup is vocal, guitar, bass, drums; no violinist (https://en.wikipedia.org/wiki/Hagane_(band)) | naive 1 (middle 1) | |
| q3:c0207 | TEARS OF TRAGEDY | instrument = violin | wrong | no violinist in lineup | naive 1 (middle 1) | |
| q3:c0208 | Foreground Eclipse | instrument = violin | wrong | no violin member | naive 1 (middle 1) | |
| q3:c0216 | Foreground Eclipse | other = female lead vocals | wrong | male vocalists | naive 1 (middle 1) | |
| q3:c0245 | playlist | genre = downtempo | wrong | no downtempo acts in playlist | naive 1 (obscure 1) | |
| q3:c0264 | Ave Mujica | genre = death metal | wrong | no death metal growls | normal 1 (whole 1) | |
| q3:c0265 | Ave Mujica | genre = extreme metal | wrong | not extreme metal | normal 1 (whole 1) | |
| q3:c0273 | Morfonica | scene = vocaloid | wrong | not vocaloid | normal 1 (whole 1) | |
| q3:c0281 | Foreground Eclipse | genre = extreme symphonic metal | wrong | not symphonic metal | no_metadata 1 (whole 1) | |
| q3:c0291 | TOKYO TEFUTEFU | genre = symphonic metal | wrong | Idol group under codomomental; no symphonic metal source (https://kprofiles.com/?p=250713) | naive 1 (whole 1) | |
| q3:c0321 | MyGO!!!!! | genre = melodic hardcore | wrong | not hardcore | normal 1 (middle 1) | |
| q3:c0341 | Foreground Eclipse | genre = melodic death metal | wrong | not melodeath | naive 1 (middle 1) | |
| q3:c0344 | 眩暈SIREN | genre = doujin rock | wrong | indie label band, not doujin | naive 1 (middle 1) | |
| q3:c0362 | SYU(from GALNERYUS) | genre = visual-leaning guitar | wrong | SYU/GALNERYUS is power metal, not visual kei. (https://en.wikipedia.org/wiki/Syu) | no_metadata 1 (obscure 1) | |
| q3:c0367 | MAZE | genre = anime rock | wrong | Metalcore/deathcore idol unit, not anime rock. (https://deadrhetoric.com/?p=78152) | no_metadata 1 (obscure 1) | |
| q3:c0386 | TOGENASHI TOGEARI | genre = post-hardcore | wrong | Sources say rock/pop-punk, not post-hardcore. (https://zh.moegirl.org.cn/en/TOGENASHI_TOGEARI) | normal 1 (whole 1) | |
| q3:c0387 | Foreground Eclipse | genre = progressive alternative rock | wrong | Doujin screamo/metal Touhou arranger, not prog rock. (https://www.last.fm/music/Foreground+Eclipse/_/Noble) | normal 1 (whole 1) | |
| q3:c0395 | Ave Mujica | genre = post-hardcore | wrong | not post-hardcore | no_metadata 1 (whole 1) | |
| q3:c0398 | Imperial Circus Dead Decadence | genre = melodic metalcore | wrong | not metalcore | no_metadata 1 (whole 1) | |
| q3:c0400 | Foreground Eclipse | genre = symphonic black metal | wrong | not black metal | no_metadata 1 (whole 1) | |
| q3:c0410 | Tsukuyomi | genre = vocaloid | wrong | human vocalist, not vocaloid | naive 1 (whole 1) | |
| q3:c0439 | Powerwolf | genre = extreme metal | wrong | not extreme metal | naive 1 (popular 1) | |
| q3:c0452 | HAGANE | genre = screamo | wrong | Power/heavy metal band, not screamo. (https://en.wikipedia.org/wiki/Hagane_(band)) | no_metadata 1 (middle 1) | |
| q3:c0453 | TEARS OF TRAGEDY | genre = screamo | wrong | not post-hardcore or screamo | no_metadata 1 (middle 1) | |
| q3:c0454 | UROBOROS | genre = post-hardcore | wrong | Visual kei rock; post-hardcore likely Dir en grey mixup. (https://en.wikipedia.org/wiki/Uroboros_(band)) | no_metadata 1 (middle 1) | |
| q3:c0455 | UROBOROS | genre = screamo | wrong | Not screamo; confused with Dir en grey album. (https://en.wikipedia.org/wiki/Uroboros_(band)) | no_metadata 1 (middle 1) | |
| q3:c0479 | Not Secured,Loose Ends | genre = digital-hardcore [hand check] | wrong | Listed post-hardcore/metalcore/alt rock; digital hardcore not found. (https://www.metalkingdom.net/band/not-secured-loose-ends-51395) | no_metadata 1 (obscure 1) | |
| q3:c0492 | SYU | genre = metalcore | wrong | not metalcore | naive 1 (obscure 1) | |
| q3:c0380 | playlist | genre = visual kei | wrong [rejudged slice: obscure correct -> wrong] | obscure: no visual kei act in slice | naive 1 (obscure 1) | |

## q3 2. partly (113)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3:c0018 | playlist | instrument = violin | partly [rejudged slice: middle partly -> correct, popular partly -> correct] | icdd, symphonic tracks use violin | normal 6 (middle 1, popular 2, whole 3); no_metadata 3 (middle 3); naive 7 (middle 3, popular 1, whole 3) | |
| q3:c0070 | playlist | genre = progressive metal | partly | polyphia collab, icdd | normal 3 (popular 3); naive 6 (middle 1, popular 2, whole 3) | |
| q3:c0024 | Ave Mujica | genre = symphonic metal | partly | gothic metal with symphonic elements | normal 5 (middle 2, whole 3); no_metadata 1 (middle 1); naive 2 (whole 2) | |
| q3:c0017 | playlist | instrument = cello | partly [rejudged slice: popular partly -> correct] | strings in tk, symphonic tracks | normal 6 (popular 3, whole 3) | |
| q3:c0005 | playlist | genre = deathcore | partly [rejudged slice: obscure partly -> correct] | some deathcore elements, icdd | normal 5 (obscure 2, popular 1, whole 2) | |
| q3:c0184 | HAGANE | genre = symphonic metal | partly | Orchestral versions exist; core style is heavy/speed metal (https://deadrhetoric.com/?p=82022) | normal 1 (middle 1); no_metadata 2 (middle 2); naive 2 (middle 2) | |
| q3:c0068 | playlist | genre = melodic metalcore | partly [rejudged slice: obscure correct -> partly, popular correct -> partly] | obscure: MAZE only loosely; popular: BABYMETAL metalcore only, not clearly melodic metalcore | no_metadata 1 (obscure 1); naive 4 (obscure 3, popular 1) | |
| q3:c0030 | TK from Ling tosite sigure | instrument = bass guitar | partly [rejudged: partly -> right] | TK is guitarist/vocalist; plays bass only secondarily; bassist is 345 (https://en.wikipedia.org/wiki/Toru_Kitajima) | normal 4 (popular 2, whole 2) | |
| q3:c0059 | BABYMETAL | genre = symphonic metal | partly | symphonic elements in some songs | normal 1 (popular 1); no_metadata 1 (whole 1); naive 2 (popular 1, whole 1) | |
| q3:c0072 | playlist | genre = art rock | partly | tk, tefutefu arty | naive 4 (middle 1, popular 2, whole 1) | |
| q3:c0080 | BABYMETAL | genre = alternative metal | partly | some nu/alt metal songs | normal 2 (popular 2); no_metadata 1 (popular 1); naive 1 (whole 1) | |
| q3:c0117 | playlist | genre = death metal | partly [rejudged slice: popular partly -> correct] | icdd melodic death only | normal 4 (popular 3, whole 1) | |
| q3:c0164 | Isiliel | genre = kawaii metal | partly | Black/atmospheric metal with J-pop melodies; kawaii metal label not used (https://en.wikipedia.org/wiki/Himari_Tsukishiro) | normal 4 (middle 3, whole 1) | |
| q3:c0195 | playlist | genre = progressive rock | partly | ling tosite sigure, icdd have prog elements | no_metadata 3 (popular 1, whole 2); naive 1 (middle 1) | |
| q3:c0396 | TK from Ling tosite sigure | genre = progressive rock | partly | defensible descriptor of complex style | normal 1 (popular 1); no_metadata 2 (popular 1, whole 1); naive 1 (popular 1) | |
| q3:c0008 | playlist | genre = post-hardcore | partly [rejudged slice: obscure correct -> partly] | obscure: MAZE core adjacent only | no_metadata 1 (obscure 1); naive 3 (obscure 3) | |
| q3:c0054 | Tsukuyomi | genre = pop-rock | partly | 月詠み is Vocaloid producer Yurii Canon's unit; pop-rock plausible, unsourced (https://realsound.jp/2021/08/post-846367.html) | normal 1 (whole 1); no_metadata 1 (whole 1); naive 1 (middle 1) | |
| q3:c0136 | playlist | genre = dance-pop | partly [rejudged slice: popular partly -> correct] | suisei, deco*27 pop tracks lean dance-pop | no_metadata 1 (popular 1); naive 2 (popular 2) | |
| q3:c0141 | Powerwolf | genre = symphonic metal | partly | power metal with symphonic/organ elements | no_metadata 1 (popular 1); naive 2 (popular 2) | |
| q3:c0193 | playlist | genre = pop punk | partly | one ok rock, togenashi togeari border pop punk | normal 1 (whole 1); no_metadata 1 (middle 1); naive 1 (middle 1) | |
| q3:c0224 | Not Secured,Loose Ends | genre = electronic | partly | electronic elements | normal 3 (obscure 3) | |
| q3:c0247 | playlist | genre = industrial rock | partly | some industrial tinges, ave mujica | naive 3 (obscure 3) | |
| q3:c0025 | Imperial Circus Dead Decadence | genre = deathcore | partly | deathcore elements | normal 2 (popular 1, whole 1) | |
| q3:c0081 | TK from Ling tosite sigure | genre = progressive metal | partly | Band described as post-hardcore, prog rock, math rock; not prog metal (https://en.wikipedia.org/wiki/Ling_Tosite_Sigure) | naive 2 (popular 1, whole 1) | |
| q3:c0100 | 9Lana | genre = pop-rock | partly | Mostly J-pop/Vocaloid covers; recent BLEACH ED Rasen is rock (https://www.sonymusic.co.jp/artist/9Lana/info/585384) | normal 2 (popular 2) | |
| q3:c0127 | Hoshimachi Suisei | genre = dance-pop | partly | some songs | normal 1 (popular 1); no_metadata 1 (popular 1) | |
| q3:c0132 | Tommy heavenly6 | language = Japanese | partly | mixes heavy english with japanese lyrics | normal 1 (popular 1); no_metadata 1 (popular 1) | |
| q3:c0154 | MyGO!!!!! | genre = pop rock | partly | more emo/alt rock | normal 2 (middle 1, whole 1) | |
| q3:c0161 | TEARS OF TRAGEDY | genre = gothic metal | partly | gothic touches, mainly power metal | normal 2 (middle 2) | |
| q3:c0182 | Foreground Eclipse | language = Japanese | partly | mostly english lyrics | normal 1 (middle 1); no_metadata 1 (middle 1) | |
| q3:c0205 | 眩暈SIREN | genre = pop rock | partly | heavier than pop rock | no_metadata 1 (middle 1); naive 1 (middle 1) | |
| q3:c0220 | playlist | genre = electronicore | partly [rejudged slice: obscure partly -> correct] | electronic elements in metalcore acts, not core label | normal 2 (obscure 2) | |
| q3:c0221 | playlist | genre = trance | partly [rejudged slice: obscure partly -> correct] | foreground eclipse trance synths only | normal 2 (obscure 2) | |
| q3:c0295 | Imperial Circus Dead Decadence | genre = symphonic black metal | partly | some blackened elements, mainly melodeath | normal 1 (popular 1); no_metadata 1 (whole 1) | |
| q3:c0306 | playlist | instrument = acoustic guitar | partly | first take versions, sparse | normal 1 (whole 1); no_metadata 1 (popular 1) | |
| q3:c0346 | TOKYO TEFUTEFU | genre = j-pop [hand check] | partly | Idol group; J-pop broad, sound heavier. (https://www.generasia.com/wiki/generasia:Featured_article_for_2018_week_9) | normal 2 (obscure 2) | |
| q3:c0383 | Imperial Circus Dead Decadence | genre = blackened melodic death metal | partly | some black metal influence, stretched | normal 2 (popular 1, whole 1) | |
| q3:c0019 | playlist | instrument = strings | partly [rejudged slice: obscure correct -> partly] | obscure: TEFUTEFU arrangements, 暁 soundtrack only | naive 2 (obscure 2) | |
| q3:c0052 | TOGENASHI TOGEARI | genre = theatrical rock | partly | stretched descriptor | no_metadata 1 (whole 1) | |
| q3:c0060 | Hoshimachi Suisei | genre = electronic pop | partly | some electronic pop | no_metadata 1 (whole 1) | |
| q3:c0061 | DECO*27 | genre = anisong | partly | some anime tie ins | no_metadata 1 (whole 1) | |
| q3:c0077 | Imperial Circus Dead Decadence | genre = technical metal | partly | technical playing | naive 1 (whole 1) | |
| q3:c0078 | Foreground Eclipse | genre = technical metal | partly | Doujin screamo/emo/metal band; technical metal not supported (https://www.last.fm/music/Foreground+Eclipse/_/Noble) | naive 1 (whole 1) | |
| q3:c0079 | Ave Mujica | genre = alternative metal | partly | Heavy/gothic/symphonic metal; metalcore, post-hardcore also listed; alt metal loose (https://en.wikipedia.org/wiki/Ave_Mujica) | naive 1 (whole 1) | |
| q3:c0124 | BABYMETAL | genre = speed metal | partly | speed metal elements | no_metadata 1 (popular 1) | |
| q3:c0126 | BABYMETAL | genre = pop | partly | pop elements | no_metadata 1 (popular 1) | |
| q3:c0156 | 眩暈SIREN | genre = post-hardcore | partly | emo/heavy alt rock, some screams | normal 1 (middle 1) | |
| q3:c0167 | STMLT | scene = idol | partly | YouTuber x girl band, not strictly idol (https://www.last.fm/music/%E3%82%B9%E3%83%86%E3%83%9F%E3%83%AC%E3%82%A4%E3%83%84/dream+walker) | normal 1 (middle 1) | |
| q3:c0173 | Tsukuyomi | genre = alternative rock | partly | Vocaloid-producer unit; alt rock plausible, unsourced (https://realsound.jp/2021/08/post-846367.html) | no_metadata 1 (middle 1) | |
| q3:c0175 | TOGENASHI TOGEARI | genre = pop punk | partly | stretched descriptor | no_metadata 1 (middle 1) | |
| q3:c0218 | 眩暈SIREN | other = female lead vocals | partly | male lead, female co-vocalist | naive 1 (middle 1) | |
| q3:c0249 | playlist | genre = dark wave | partly | dark atmosphere but no darkwave acts | naive 1 (obscure 1) | |
| q3:c0260 | WAGAMAMA RAKIA | genre = alt-idol | partly | rock band not idol, idol-ish image | normal 1 (whole 1) | |
| q3:c0262 | MAZE | genre = alt-idol | partly | Idol metal group blending idol and band; alt-idol loosely fits (https://uniteasia.org/enter-shinjuku-japanese-electronicore-bands-ryan-dyer/) | normal 1 (whole 1) | |
| q3:c0266 | Imperial Circus Dead Decadence | genre = gothic metal | partly | gothic elements present but not core label | normal 1 (whole 1) | |
| q3:c0279 | Hoshimachi Suisei | other = Vocaloid-adjacent | partly | Not Vocaloid; works with Vocaloid producers like Tsumiki (https://en.wikipedia.org/wiki/Bibbidiba) | no_metadata 1 (whole 1) | |
| q3:c0283 | WAGAMAMA RAKIA | genre = alternative idol rock | partly | alt rock band, not idol | no_metadata 1 (whole 1) | |
| q3:c0284 | MAZE | genre = alternative idol rock | partly | Idol metal/electronicore hybrid; label loosely fits (https://uniteasia.org/enter-shinjuku-japanese-electronicore-bands-ryan-dyer/) | no_metadata 1 (whole 1) | |
| q3:c0292 | TK from Ling tosite sigure | genre = progressive post-hardcore | partly | defensible descriptor of complex style | normal 1 (popular 1) | |
| q3:c0294 | BABYMETAL | genre = j-pop | partly | j-pop fusion | normal 1 (popular 1) | |
| q3:c0302 | Tommy heavenly6 | genre = pop punk | partly | some punkish tracks, not core label | normal 1 (popular 1) | |
| q3:c0307 | TK from Ling tosite sigure | genre = progressive | partly | defensible descriptor of complex style | naive 1 (popular 1) | |
| q3:c0309 | Imperial Circus Dead Decadence | genre = visual kei | partly | visual kei aesthetics, doujin metal circle | naive 1 (popular 1) | |
| q3:c0311 | Hoshimachi Suisei | genre = dance-rock | partly | some songs | naive 1 (popular 1) | |
| q3:c0322 | MyGO!!!!! | genre = emo pop | partly | emotional rock, stretched | normal 1 (middle 1) | |
| q3:c0329 | nowisee | genre = j-pop | partly | Cross-content band; J-pop label loose, no source. (https://realsound.jp/2022/02/post-964207_2.html) | normal 1 (middle 1) | |
| q3:c0335 | UROBOROS | genre = gothic metal | partly | Visual kei rock with metal/electronic; gothic not documented. (https://en.wikipedia.org/wiki/Uroboros_(band)) | no_metadata 1 (middle 1) | |
| q3:c0336 | Isiliel | genre = gothic metal | partly | Gothic atmosphere within black/power metal blend. (https://deadrhetoric.com/?p=77790) | no_metadata 1 (middle 1) | |
| q3:c0345 | playlist | genre = emo | partly [rejudged slice: middle partly -> correct] | one ok rock, nowisee emo leaning | naive 1 (middle 1) | |
| q3:c0352 | playlist | genre = noise | partly [rejudged slice: obscure partly -> correct] | ling tosite sigure noisy elements | normal 1 (obscure 1) | |
| q3:c0354 | playlist | genre = video game | partly [rejudged slice: obscure partly -> correct] | few game related tracks | normal 1 (obscure 1) | |
| q3:c0360 | Not Secured,Loose Ends | genre = metalcore | partly | heavy sound, metalcore elements | no_metadata 1 (obscure 1) | |
| q3:c0364 | zts | genre = ambient [hand check] | partly | Umineko score has ambient pieces; not main label. (https://codeztslabel.bandcamp.com/album/musicboxred) | no_metadata 1 (obscure 1) | |
| q3:c0368 | MAZE | genre = pop | partly | J-pop hooks inside extreme idol unit. (https://deadrhetoric.com/?p=78152) | no_metadata 1 (obscure 1) | |
| q3:c0374 | MAZE | genre = loudrock idol [hand check] | partly | Loud metal-heavy idol unit; label unused by sources. (https://deadrhetoric.com/?p=78152) | naive 1 (obscure 1) | |
| q3:c0377 | playlist | genre = electropunk | partly | stmlt, foreground eclipse loosely | naive 1 (obscure 1) | |
| q3:c0381 | playlist | genre = digital rock | partly | vague label, digital rock elements | naive 1 (obscure 1) | |
| q3:c0384 | TK from Ling tosite sigure | genre = progressive alternative rock | partly | defensible descriptor of complex style | normal 1 (whole 1) | |
| q3:c0385 | TOGENASHI TOGEARI | genre = progressive alternative rock | partly | Rock with complexity; fan wiki says pop-punk. (https://deadrhetoric.com/?p=77031) | normal 1 (whole 1) | |
| q3:c0389 | Hoshimachi Suisei | genre = anime pop | partly | anime styled | normal 1 (whole 1) | |
| q3:c0392 | DECO*27 | genre = anime pop | partly | not mainly anime | normal 1 (whole 1) | |
| q3:c0397 | Tsukuyomi | genre = melodic rock | partly | Dramatic rock project of Vocaloid producer Yurry Canon. (https://realsound.jp/2021/08/post-846367.html) | no_metadata 1 (whole 1) | |
| q3:c0399 | Foreground Eclipse | genre = extreme metal | partly | Screamo/doujin metal; extreme metal stretched. (https://www.spirit-of-metal.com/cn/album/Missing,Loving..._and_Suffering/196167) | no_metadata 1 (whole 1) | |
| q3:c0403 | Not Secured,Loose Ends | genre = metal | partly | heavy songs | no_metadata 1 (whole 1) | |
| q3:c0405 | playlist | genre = idol-core | partly | idol metal present, label informal | no_metadata 1 (whole 1) | |
| q3:c0409 | TK from Ling tosite sigure | genre = technical J-rock | partly | defensible descriptor of complex style | naive 1 (whole 1) | |
| q3:c0417 | playlist | genre = progressive post-hardcore | partly | ling tosite sigure related, stretched | naive 1 (whole 1) | |
| q3:c0419 | TK from Ling tosite sigure | instrument = strained vocals | partly | defensible descriptor of complex style | normal 1 (popular 1) | |
| q3:c0421 | Kano | genre = pop-rock | partly | Listed J-pop and anison; pop-rock plausible. (https://en.wikipedia.org/wiki/Kano_(Japanese_musician)) | normal 1 (popular 1) | |
| q3:c0425 | Imperial Circus Dead Decadence | genre = avant-garde metal | partly | Blends many metal styles; avant-garde label defensible. (https://en.wikipedia.org/wiki/Imperial_Circus_Dead_Decadence) | normal 1 (popular 1) | |
| q3:c0430 | playlist | genre = blackened melodic death metal | partly [rejudged slice: popular partly -> correct] | icdd has extreme metal elements | normal 1 (popular 1) | |
| q3:c0432 | playlist | genre = avant-garde metal | partly | icdd experimental metal, stretched | normal 1 (popular 1) | |
| q3:c0435 | BABYMETAL | genre = melodic power metal | partly | some songs only | naive 1 (popular 1) | |
| q3:c0436 | BABYMETAL | genre = extreme metal | partly | Kawaii metal; extreme metal only as influence. (https://www.complex.com/music/a/brendan-frederick/babymetal-japanese-metal-band-guide) | naive 1 (popular 1) | |
| q3:c0437 | Imperial Circus Dead Decadence | genre = melodic power metal | partly | Power metal listed among many styles. (https://en.wikipedia.org/wiki/Imperial_Circus_Dead_Decadence) | naive 1 (popular 1) | |
| q3:c0441 | Isiliel | scene = alt-idol | partly | Solo of Necronomidol member; idol-metal blend. (https://eternal-terror.com/?p=71273) | normal 1 (middle 1) | |
| q3:c0442 | STMLT | scene = alt-idol | partly | Band-YouTuber group with idol traits, heavy sound. (https://deadrhetoric.com/?p=73141) | normal 1 (middle 1) | |
| q3:c0445 | The Winking Owl | genre = melodic rock | partly | stretched but defensible | normal 1 (middle 1) | |
| q3:c0449 | Ave Mujica | genre = alternative rock | partly | stretched | no_metadata 1 (middle 1) | |
| q3:c0458 | Jun Maeda, yanaginagi | genre = pop rock | partly | Plausible; collaboration genre unconfirmed. (https://en.wikipedia.org/wiki/Nagi_Yanagi) | no_metadata 1 (middle 1) | |
| q3:c0463 | nowisee | genre = alternative rock | partly | Rock-based cross-content project; label unsourced. (https://jrocknews.com/2021/06/nowisees-first-music-release-in-4-years-not-the-end.html) | naive 1 (middle 1) | |
| q3:c0468 | playlist | genre = indie rock | partly | a few indie leaning acts | naive 1 (middle 1) | |
| q3:c0477 | TOKYO TEFUTEFU | genre = theatrical alternative rock [hand check] | partly | Alt-idol group; theatrical alt rock unsourced. (https://www.generasia.com/wiki/generasia:Featured_article_for_2018_week_9) | no_metadata 1 (obscure 1) | |
| q3:c0478 | TOKYO TEFUTEFU | genre = screamo-infused alt-idol | partly | Alt-idol under codomomental; screamo plausible, unsourced. (https://www.generasia.com/wiki/generasia:Featured_article_for_2018_week_9) | no_metadata 1 (obscure 1) | |
| q3:c0488 | MAZE | genre = alternative idol | partly | Extreme idol unit; alt-idol close. (https://deadrhetoric.com/?p=78152) | naive 1 (obscure 1) | |
| q3:c0489 | MAZE | genre = loud rock [hand check] | partly | Loud heavy sound; label absent from sources. (https://deadrhetoric.com/?p=78152) | naive 1 (obscure 1) | |
| q3:c0496 | playlist | genre = dramatic post-hardcore | partly | tk and similar, stretched | naive 1 (obscure 1) | |
| q3:c0498 | playlist | genre = digital hardcore | partly [rejudged slice: obscure partly -> correct] | foreground eclipse loosely, stretched | naive 1 (obscure 1) | |
| q3:c0499 | playlist | instrument = sampler | partly | electronic tracks may use samplers | naive 1 (obscure 1) | |
| q3:c0003 | playlist | genre = gothic metal | partly [rejudged slice: obscure correct -> partly] | obscure: TEFUTEFU dark gothic idol rock, no gothic metal act | naive 1 (obscure 1) | |
| q3:c0004 | playlist | genre = symphonic metal | partly [rejudged slice: obscure correct -> partly] | obscure: SYU neoclassical only | naive 1 (obscure 1) | |
| q3:c0007 | playlist | genre = alternative metal | partly [rejudged slice: obscure correct -> partly] | obscure: TEFUTEFU heavy alt rock borderline | naive 1 (obscure 1) | |
| q3:c0067 | playlist | genre = pop rock | partly [rejudged slice: obscure correct -> partly] | obscure: TEFUTEFU and Rem only loosely | naive 1 (obscure 1) | |

## q3 3. hand check, judge unverifiable (12)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3:c0022 | Not Secured,Loose Ends | genre = industrial [hand check] | unverifiable | Sources list J-pop, post-hardcore, alt rock, kawaii metal, death rock; no industrial (https://www.metalkingdom.net/band/not-secured-loose-ends-51395) | normal 4 (obscure 2, whole 2) | |
| q3:c0225 | Not Secured,Loose Ends | genre = noise [hand check] | unverifiable | No noise tag found; tags are J-pop, post-hardcore, kawaii metal (https://www.metalkingdom.net/band/not-secured-loose-ends-51395) | normal 3 (obscure 3) | |
| q3:c0227 | zts | genre = trance [hand check] | unverifiable | zts is doujin VN arranger; no trance tag found (https://www.last.fm/ja/music/zts/_/lastend) | normal 2 (obscure 2) | |
| q3:c0237 | 暁 | language = Japanese [hand check] | unverifiable | Could not identify artist 暁; Japanese plausible (https://www.anitrendz.com/news/2023/10/25/hoshimachi-suisei-dances-in-the-night-in-midnight-grand-orchestras-midnight-mission-anime-music-video) | normal 1 (obscure 1); no_metadata 1 (obscure 1) | |
| q3:c0236 | 暁 | genre = soundtrack [hand check] | unverifiable | Could not identify artist 暁 (https://www.anitrendz.com/news/2023/10/25/hoshimachi-suisei-dances-in-the-night-in-midnight-grand-orchestras-midnight-mission-anime-music-video) | normal 1 (obscure 1) | |
| q3:c0253 | 暁 | genre = visual kei [hand check] | unverifiable | Could not identify artist 暁 (https://www.anitrendz.com/news/2023/10/25/hoshimachi-suisei-dances-in-the-night-in-midnight-grand-orchestras-midnight-mission-anime-music-video) | naive 1 (obscure 1) | |
| q3:c0254 | 暁 | genre = J-rock [hand check] | unverifiable | Could not identify artist 暁 (https://www.anitrendz.com/news/2023/10/25/hoshimachi-suisei-dances-in-the-night-in-midnight-grand-orchestras-midnight-mission-anime-music-video) | naive 1 (obscure 1) | |
| q3:c0256 | zts | genre = downtempo [hand check] | unverifiable | No downtempo tag found for zts (https://www.last.fm/ja/music/zts/_/lastend) | naive 1 (obscure 1) | |
| q3:c0349 | 暁 | genre = video game [hand check] | unverifiable | No source identifies 暁 or its genre; maybe Touhou circle. (https://www.last.fm/music/Akatsuki+Records/HELLOHELL) | normal 1 (obscure 1) | |
| q3:c0371 | 暁 | genre = anime rock [hand check] | unverifiable | No source for 暁 genre. (https://www.last.fm/music/Akatsuki+Records/HELLOHELL) | no_metadata 1 (obscure 1) | |
| q3:c0471 | zts | genre = doujin trance [hand check] | unverifiable | No source for trance; zts is doujin game composer. (https://www.last.fm/tag/code+zts+label/artists) | normal 1 (obscure 1) | |
| q3:c0472 | 暁 | genre = video game soundtrack [hand check] | unverifiable | No source on 暁 soundtrack work. (https://www.last.fm/music/Akatsuki+Records/HELLOHELL) | normal 1 (obscure 1) | |

## q3 rejudged to right

instrument claims rejudged by audible instrumentation in the artist's recordings, not who plays it. rows stay in their table with the tag above.

playlist-level claims were also rejudged per slice against the tracks each slice received (q3/shadow_slice_rejudge/prompt.md); rows carry [rejudged slice: ...]. a new row for a claim that was correct is judged on its listed slices only. an owner verdict on such a row applies to the whole claim.

- q3:c0031 TK from Ling tosite sigure: instrument = drums (was wrong)
- q3:c0034 TK from Ling tosite sigure: instrument = violin (was wrong)
- q3:c0030 TK from Ling tosite sigure: instrument = bass guitar (was partly)
- q3:c0136 playlist: genre = dance-pop (was partly, slice rejudge)
- q3:c0430 playlist: genre = blackened melodic death metal (was partly, slice rejudge)
- q3:c0345 playlist: genre = emo (was partly, slice rejudge)
- q3:c0220 playlist: genre = electronicore (was partly, slice rejudge)
- q3:c0221 playlist: genre = trance (was partly, slice rejudge)
- q3:c0352 playlist: genre = noise (was partly, slice rejudge)
- q3:c0354 playlist: genre = video game (was partly, slice rejudge)
- q3:c0498 playlist: genre = digital hardcore (was partly, slice rejudge)

## q3b 1. wrong (21)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3b:c0007 | playlist | genre = post-hardcore | wrong | only HARU NEMURI touches post-hardcore, minor part | normal 3 (mid 3) | |
| q3b:c0085 | playlist | genre = post-punk | wrong | playlist is shoegaze/dream pop; no post-punk core (https://spool1991.bandcamp.com/album/spool) | naive 3 (mid 3) | |
| q3b:c0018 | 宇宙ネコ子 | instrument = drums (drum set) [hand check] | wrong [rejudged: wrong -> right] | duo of vocals/guitar members; no drummer listed (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | normal 1 (mid 1) | |
| q3b:c0039 | Ako | genre = spoken-word | wrong | sung alternative pop, not spoken word (https://schedule.sxsw.com/2024/artists/2195165) | no_metadata 1 (mid 1) | |
| q3b:c0057 | 宇宙ネコ子 | genre = post-punk | wrong | dream pop/shoegaze duo, no post-punk descriptor found (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | naive 1 (mid 1) | |
| q3b:c0059 | 宇宙ネコ子 | genre = experimental rock | wrong | melodic dream pop, not experimental rock (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | naive 1 (mid 1) | |
| q3b:c0062 | HARU NEMURI | genre = shoegaze | wrong | poetry rap, post-hardcore, experimental pop; not shoegaze (https://www.wikipedia.org/wiki/Haru_Nemuri) | naive 1 (mid 1) | |
| q3b:c0063 | HARU NEMURI | genre = dream pop | wrong | aggressive poetry rap/post-hardcore, not dream pop (https://www.wikipedia.org/wiki/Haru_Nemuri) | naive 1 (mid 1) | |
| q3b:c0072 | macaroom | genre = shoegaze | wrong | macaroom is electronic pop, not shoegaze | naive 1 (mid 1) | |
| q3b:c0074 | macaroom | genre = noise pop | wrong | no noise pop guitars | naive 1 (mid 1) | |
| q3b:c0075 | macaroom | genre = indie rock | wrong | electronic duo, not rock | naive 1 (mid 1) | |
| q3b:c0076 | macaroom | genre = alternative rock | wrong | electronic duo, not rock | naive 1 (mid 1) | |
| q3b:c0078 | macaroom | genre = post-punk | wrong | no post-punk elements | naive 1 (mid 1) | |
| q3b:c0080 | macaroom | genre = experimental rock | wrong | electronic, not rock | naive 1 (mid 1) | |
| q3b:c0093 | playlist | instrument = acoustic guitar | wrong | guitar-driven distorted electric shoegaze dominates (https://spool1991.bandcamp.com/album/spool) | naive 1 (mid 1) | |
| q3b:c0108 | 溶けない名前 | genre = ethereal wave | wrong | shoegaze and alt rock, not ethereal wave | naive 1 (mid 1) | |
| q3b:c0109 | SPOOL | genre = ethereal wave | wrong | shoegaze/US alt rock influences, not ethereal wave (https://spool1991.bandcamp.com/album/spool) | naive 1 (mid 1) | |
| q3b:c0111 | 宇宙ネコ子 | genre = ambient | wrong | bedroom dream pop, not ambient | naive 1 (mid 1) | |
| q3b:c0113 | HARU NEMURI | genre = ambient | wrong | not ambient | naive 1 (mid 1) | |
| q3b:c0118 | Ako | genre = ambient [hand check] | wrong | alternative rock/R&B, not ambient (https://schedule.sxsw.com/2024/artists/2195165) | naive 1 (mid 1) | |
| q3b:c0128 | Plastic Girl In Closet | genre = art pop [hand check] | wrong | self-described shoegaze and guitar pop (https://pgic.bandcamp.com/track/ramune-river) | naive 1 (mid 1) | |

## q3b 2. partly (46)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3b:c0004 | playlist | genre = j-rock | partly | japanese rock bands, but indie scene not mainstream j-rock | normal 3 (mid 3); no_metadata 3 (mid 3); naive 3 (mid 3) | |
| q3b:c0006 | playlist | genre = indie pop | partly | 宇宙ネコ子 and some tracks fit indie pop | normal 3 (mid 3); no_metadata 2 (mid 2); naive 3 (mid 3) | |
| q3b:c0012 | SPOOL | genre = dream pop | partly | shoegaze band with dreamy elements | normal 2 (mid 2); no_metadata 1 (mid 1); naive 3 (mid 3) | |
| q3b:c0028 | playlist | instrument = synthesizer | partly | synths in some tracks, not dominant | no_metadata 2 (mid 2); naive 3 (mid 3) | |
| q3b:c0087 | playlist | genre = art pop | partly | fits a few tracks like haru nemuri, macaroom | normal 2 (mid 2); naive 3 (mid 3) | |
| q3b:c0030 | 溶けない名前 | genre = dream pop | partly | dreamy elements but more shoegaze/alt | no_metadata 1 (mid 1); naive 3 (mid 3) | |
| q3b:c0033 | Oeil | genre = indie rock | partly | Tokyo shoegaze band with indie pop elements (https://www.destroyexist.com/2021/01/oeil-perfect.html) | no_metadata 2 (mid 2); naive 2 (mid 2) | |
| q3b:c0005 | playlist | genre = j-pop | partly | only a few tracks like Ai Higuchi, macaroom | normal 3 (mid 3) | |
| q3b:c0015 | 宇宙ネコ子 | genre = indie rock | partly | more dream pop/indie pop than rock | normal 2 (mid 2); naive 1 (mid 1) | |
| q3b:c0043 | SPOOL | genre = noise pop | partly | noise pop overlap with shoegaze | no_metadata 1 (mid 1); naive 2 (mid 2) | |
| q3b:c0046 | 溶けない名前 | genre = noise pop | partly | shoegaze with intense feedback noise and sweet pop melodies (https://spaceecho.chromewaves.net/?p=4940) | no_metadata 1 (mid 1); naive 2 (mid 2) | |
| q3b:c0050 | Oeil | genre = noise pop | partly | shoegaze/dream pop with distortion; noise pop close but loose (https://www.destroyexist.com/2021/01/oeil-perfect.html) | no_metadata 1 (mid 1); naive 2 (mid 2) | |
| q3b:c0051 | Oeil | genre = alternative rock | partly | primarily shoegaze, an alternative rock offshoot (https://oeil.bandcamp.com/track/perfect) | normal 1 (mid 1); no_metadata 1 (mid 1); naive 1 (mid 1) | |
| q3b:c0086 | playlist | genre = post-rock | partly | shoegaze overlaps loosely, minor part | no_metadata 1 (mid 1); naive 2 (mid 2) | |
| q3b:c0008 | playlist | genre = singer-songwriter | partly | only Ai Higuchi, Ako minor part | normal 2 (mid 2) | |
| q3b:c0011 | 溶けない名前 | genre = j-rock | partly | japanese rock band, indie rather than j-rock | normal 2 (mid 2) | |
| q3b:c0017 | 宇宙ネコ子 | instrument = bass guitar | partly [rejudged: partly -> right] | bass played by former member Tanabe; current duo lineup lacks dedicated bassist (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | normal 2 (mid 2) | |
| q3b:c0019 | HARU NEMURI | genre = indie pop | partly | art pop/indie, loosely indie pop | normal 1 (mid 1); naive 1 (mid 1) | |
| q3b:c0037 | 宇宙ネコ子 | genre = lo-fi [hand check] | partly | hazy bedroom dream pop sound; lo-fi is a loose descriptor (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | no_metadata 2 (mid 2) | |
| q3b:c0058 | 宇宙ネコ子 | genre = art pop [hand check] | partly | dream pop; art pop not cited by sources (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | naive 2 (mid 2) | |
| q3b:c0092 | playlist | instrument = piano | partly | keyboards in Tokenai Namae and macaroom; minor part (https://spaceecho.chromewaves.net/?p=4940) | naive 2 (mid 2) | |
| q3b:c0103 | HARU NEMURI | genre = post-rock [hand check] | partly | post-hardcore/experimental; post-rock only loosely attached (https://www.wikipedia.org/wiki/Haru_Nemuri) | no_metadata 1 (mid 1); naive 1 (mid 1) | |
| q3b:c0106 | playlist | instrument = keyboard | partly | synths present in part | naive 2 (mid 2) | |
| q3b:c0022 | macaroom | genre = j-pop [hand check] | partly | described as Japanese electronic band with pop vocals (https://www-integration.nts.live/artists/104560-macaroom) | normal 1 (mid 1) | |
| q3b:c0040 | Ako | genre = art rock [hand check] | partly | avant-garde alternative rock leaning; art rock a stretch (https://schedule.sxsw.com/2024/artists/2195165) | no_metadata 1 (mid 1) | |
| q3b:c0054 | 宇宙ネコ子 | genre = shoegaze | partly | shoegaze-tinged dream pop | naive 1 (mid 1) | |
| q3b:c0055 | 宇宙ネコ子 | genre = noise pop | partly | listed as dream pop, shoegaze; noise pop adjacent (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | naive 1 (mid 1) | |
| q3b:c0064 | HARU NEMURI | genre = noise pop | partly | noise pop elements present | naive 1 (mid 1) | |
| q3b:c0065 | HARU NEMURI | genre = indie rock | partly | rock elements, more art pop/rap | naive 1 (mid 1) | |
| q3b:c0067 | HARU NEMURI | genre = post-punk | partly | punk and noise influences, not clearly post-punk | naive 1 (mid 1) | |
| q3b:c0073 | macaroom | genre = dream pop | partly | dreamy electronic pop, loose fit | naive 1 (mid 1) | |
| q3b:c0077 | macaroom | genre = indie pop | partly | indie electronic pop, loosely indie pop | naive 1 (mid 1) | |
| q3b:c0088 | playlist | genre = experimental rock | partly | minor part of playlist | naive 1 (mid 1) | |
| q3b:c0089 | playlist | genre = electropop | partly | minor part: macaroom, aiobahn, some oeil | naive 1 (mid 1) | |
| q3b:c0091 | playlist | instrument = drum machine | partly | used by oeil and some tracks, not core | naive 1 (mid 1) | |
| q3b:c0097 | HARU NEMURI | genre = j-pop | partly | japanese pop adjacent but alternative | normal 1 (mid 1) | |
| q3b:c0102 | Ai Higuchi | genre = folk | partly | singer-songwriter pop with folk leaning | normal 1 (mid 1) | |
| q3b:c0105 | playlist | genre = ethereal wave | partly | dreamy reverb sound overlaps, but core is shoegaze not ethereal wave (https://www.destroyexist.com/2021/01/oeil-perfect.html) | naive 1 (mid 1) | |
| q3b:c0110 | Oeil | genre = ethereal wave | partly | ethereal dream pop, loosely fits | naive 1 (mid 1) | |
| q3b:c0112 | 宇宙ネコ子 | genre = indie electronica [hand check] | partly | guitar dream pop duo with programmed elements (https://en.wikipedia.org/wiki/Uchuu_Nekoko) | naive 1 (mid 1) | |
| q3b:c0114 | HARU NEMURI | genre = indie electronica | partly | electronica listed among her influences (https://www.wikipedia.org/wiki/Haru_Nemuri) | naive 1 (mid 1) | |
| q3b:c0115 | macaroom | genre = ambient [hand check] | partly | electronic band with ambient textures; not primarily ambient (https://www-integration.nts.live/artists/104560-macaroom) | naive 1 (mid 1) | |
| q3b:c0117 | Ako | genre = art pop [hand check] | partly | avant-garde alternative pop; art pop a loose fit (https://schedule.sxsw.com/2024/artists/2195165) | naive 1 (mid 1) | |
| q3b:c0119 | Ako | genre = indie electronica | partly | electronica cited as an influence (https://schedule.sxsw.com/2024/artists/2195165) | naive 1 (mid 1) | |
| q3b:c0122 | 溶けない名前 | instrument = female vocals | partly | mostly male vocals, some female guests | naive 1 (mid 1) | |
| q3b:c0127 | Plastic Girl In Closet | genre = post-rock | partly | shoegaze with some post-rock touches | naive 1 (mid 1) | |

## q3b 3. hand check, judge unverifiable (1)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3b:c0052 | Oeil | language = Japanese [hand check] | unverifiable | Tokyo band; English titles, lyric language not confirmed (https://oeil.bandcamp.com/track/perfect) | normal 1 (mid 1); naive 1 (mid 1) | |

## q3b rejudged to right

instrument claims rejudged by audible instrumentation in the artist's recordings, not who plays it. rows stay in their table with the tag above.

- q3b:c0018 宇宙ネコ子: instrument = drums (drum set) [hand check] (was wrong)
- q3b:c0017 宇宙ネコ子: instrument = bass guitar (was partly)

## q3c 1. wrong (10)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3c:c0083 | playlist | genre = crossover thrash | wrong | no crossover bands | naive 3 (mid 3) | |
| q3c:c0018 | Töxik Death | scene = Scandinavia | wrong | Canadian band, not Scandinavian | normal 1 (mid 1) | |
| q3c:c0053 | Attomica | genre = blackened thrash | wrong | classic thrash, not blackened | no_metadata 1 (mid 1) | |
| q3c:c0055 | Flageladör | genre = blackened thrash | wrong | speed/heavy metal | no_metadata 1 (mid 1) | |
| q3c:c0078 | Witchburner | genre = black metal | wrong | thrash band, not black metal | naive 1 (mid 1) | |
| q3c:c0097 | playlist | genre = old school death metal | wrong | speed/thrash, not death metal | naive 1 (mid 1) | |
| q3c:c0098 | playlist | genre = blackened death metal | wrong | not death metal focused | naive 1 (mid 1) | |
| q3c:c0114 | Hellbringer | scene = European underground | wrong | Australian band | no_metadata 1 (mid 1) | |
| q3c:c0117 | Whipstriker | scene = European underground | wrong | Brazilian band | no_metadata 1 (mid 1) | |
| q3c:c0123 | Witchtrap | scene = European underground | wrong | Colombian band | no_metadata 1 (mid 1) | |

## q3c 2. partly (33)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3c:c0035 | playlist | genre = heavy metal | partly | some heavy/speed acts | normal 3 (mid 3); no_metadata 3 (mid 3); naive 3 (mid 3) | |
| q3c:c0037 | playlist | genre = death metal | partly | few death/thrash acts | normal 3 (mid 3); naive 2 (mid 2) | |
| q3c:c0076 | Witchburner | genre = blackened thrash metal | partly | German thrash, some blackened edge | normal 2 (mid 2); no_metadata 1 (mid 1); naive 2 (mid 2) | |
| q3c:c0105 | BÜTCHER | genre = blackened thrash metal | partly | Belgian speed metal, not blackened | normal 1 (mid 1); no_metadata 1 (mid 1) | |
| q3c:c0106 | Whipstriker | genre = blackened thrash metal | partly | Brazilian black/speed metal | normal 1 (mid 1); no_metadata 1 (mid 1) | |
| q3c:c0005 | Hellbringer | scene = Australian blackened thrash/death | partly | Australian, but speed/thrash rather than death | normal 1 (mid 1) | |
| q3c:c0029 | Attomica | genre = speed metal | partly | mainly thrash metal | normal 1 (mid 1) | |
| q3c:c0031 | Apokalyptic Raids | genre = speed metal | partly | black/thrash with heavy and speed elements | normal 1 (mid 1) | |
| q3c:c0042 | Hexecutor | genre = blackened thrash | partly | more speed/heavy metal | no_metadata 1 (mid 1) | |
| q3c:c0044 | Witchburner | genre = blackened thrash | partly | mostly thrash/speed | no_metadata 1 (mid 1) | |
| q3c:c0051 | Vomitor | genre = blackened thrash | partly | more death/thrash | no_metadata 1 (mid 1) | |
| q3c:c0052 | Hypnosia | genre = blackened thrash | partly | plain thrash metal | no_metadata 1 (mid 1) | |
| q3c:c0054 | Bewitched | genre = blackened thrash | partly | blackened speed/heavy | no_metadata 1 (mid 1) | |
| q3c:c0057 | Hexecutor | instrument = harsh vocals [hand check] | partly | French thrash band; vocals shouted, not clearly harsh (https://www.spirit-of-metal.com/fr/band/Hexecutor) | no_metadata 1 (mid 1) | |
| q3c:c0070 | Flageladör | instrument = harsh vocals | partly | Speed/thrash with NWOBHM; raspy but not purely harsh (https://www.angrymetalguy.com/flagelador-predilecao-pelo-macabro-review/) | no_metadata 1 (mid 1) | |
| q3c:c0072 | Nocturnal | genre = black metal | partly | blackened influence, not pure black metal | naive 1 (mid 1) | |
| q3c:c0075 | Hexecutor | genre = black metal | partly | black influence only | naive 1 (mid 1) | |
| q3c:c0077 | Witchburner | genre = speed metal | partly | thrash with speed elements | naive 1 (mid 1) | |
| q3c:c0080 | Hellbringer | genre = black metal | partly | blackened speed, black influence | naive 1 (mid 1) | |
| q3c:c0084 | playlist | scene = teutonic thrash | partly | some German thrash bands, minority | naive 1 (mid 1) | |
| q3c:c0085 | playlist | scene = South American thrash | partly | few Brazilian bands present | naive 1 (mid 1) | |
| q3c:c0091 | playlist | genre = rock | partly | metal broadly rock, overstated | normal 1 (mid 1) | |
| q3c:c0092 | playlist | scene = Germany | partly | several German bands, not majority | normal 1 (mid 1) | |
| q3c:c0093 | playlist | scene = Sweden | partly | few Swedish bands | normal 1 (mid 1) | |
| q3c:c0094 | playlist | scene = Norway | partly | Condor, Deathhammer only | normal 1 (mid 1) | |
| q3c:c0095 | playlist | scene = Brazil | partly | several Brazilian bands, minority | normal 1 (mid 1) | |
| q3c:c0096 | playlist | scene = Australia | partly | Hellbringer, Vomitor only | normal 1 (mid 1) | |
| q3c:c0101 | playlist | genre = Teutonic thrash | partly | some German thrash bands | naive 1 (mid 1) | |
| q3c:c0102 | playlist | scene = Brazilian extreme metal | partly | minor Brazilian presence | naive 1 (mid 1) | |
| q3c:c0108 | playlist | genre = traditional underground thrash metal | partly | more blackened than traditional | normal 1 (mid 1) | |
| q3c:c0122 | Witchtrap | genre = blackened thrash metal | partly | speed/thrash with black edge | no_metadata 1 (mid 1) | |
| q3c:c0125 | playlist | era = 1980s | partly | 80s style, mostly modern bands | no_metadata 1 (mid 1) | |
| q3c:c0126 | playlist | genre = first-wave black metal | partly | first-wave influence, not first-wave bands | naive 1 (mid 1) | |

## q3c 3. hand check, judge unverifiable (6)

| id | subject | claim | judge verdict | evidence | arms (counts) | owner verdict |
|---|---|---|---|---|---|---|
| q3c:c0059 | Witchburner | instrument = harsh vocals [hand check] | unverifiable | Black/thrash style likely harsh; no source found () | no_metadata 1 (mid 1) | |
| q3c:c0061 | Hellbringer | instrument = harsh vocals [hand check] | unverifiable | Black/thrash style likely harsh; no source found () | no_metadata 1 (mid 1) | |
| q3c:c0065 | Evilcult | instrument = harsh vocals [hand check] | unverifiable | Black/speed style likely harsh; no source found () | no_metadata 1 (mid 1) | |
| q3c:c0067 | Hypnosia | instrument = harsh vocals [hand check] | unverifiable | Death/thrash style likely harsh; no source found () | no_metadata 1 (mid 1) | |
| q3c:c0068 | Attomica | instrument = harsh vocals [hand check] | unverifiable | Thrash style likely harsh; no source found () | no_metadata 1 (mid 1) | |
| q3c:c0069 | Bewitched | instrument = harsh vocals [hand check] | unverifiable | Band details not found () | no_metadata 1 (mid 1) | |
