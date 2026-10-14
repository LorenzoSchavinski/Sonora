# Q7 web prompts (gemini website)

## Instructions

- new chat per prompt
- memory / personalization off (turn off past chats and personalization)
- note the model shown in the UI at the top of this file
- paste the answer back under each prompt in its `answer:` block

model shown: Gemini 3.8 Flash via Google Antigravity

## r01 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: recommend me some japanese rock with heavy guitars

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "PassCode",
      "title": "Ray"
    },
    {
      "artist": "Unlucky Morpheus",
      "title": "Knight of Sword"
    },
    {
      "artist": "BAND-MAID",
      "title": "Dice"
    },
    {
      "artist": "Nemophila",
      "title": "OIRAN"
    },
    {
      "artist": "Fear, and Loathing in Las Vegas",
      "title": "Rave-up Tonight"
    }
  ]
}
```

## r02 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: me indica umas músicas de j-pop animadas

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "YOASOBI",
      "title": "Idol"
    },
    {
      "artist": "Polkadot Stingray",
      "title": "Telecaster Stripes"
    },
    {
      "artist": "LiSA",
      "title": "Gurenge"
    },
    {
      "artist": "ZUTOMAYO",
      "title": "Byoushinwo Kamu"
    },
    {
      "artist": "Kessoku Band",
      "title": "Seishun Complex"
    }
  ]
}
```

## r03 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: I want symphonic metal with female vocals

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Unlucky Morpheus",
      "title": "Knight of Sword"
    },
    {
      "artist": "Aldious",
      "title": "Dominator"
    },
    {
      "artist": "LOVEBITES",
      "title": "Judgement Day"
    },
    {
      "artist": "ELFENSJiON",
      "title": "STIGMA"
    },
    {
      "artist": "Yousei Teikoku",
      "title": "flamma idola"
    }
  ]
}
```

## r04 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: quero ouvir gothic metal, coisa bem sombria

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Tristania",
      "title": "Beyond the Veil"
    },
    {
      "artist": "Theatre of Tragedy",
      "title": "Der Tanz der Schatten"
    },
    {
      "artist": "Sirenia",
      "title": "Sister Nightfall"
    },
    {
      "artist": "Draconian",
      "title": "The Cry of Silence"
    },
    {
      "artist": "Ali Project",
      "title": "Seigetsuki"
    }
  ]
}
```

## r05 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: give me some melodic death metal

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Serenity In Murder",
      "title": "The Eclipse"
    },
    {
      "artist": "Blood Stain Child",
      "title": "FREEDOM"
    },
    {
      "artist": "GYZE",
      "title": "Desire"
    },
    {
      "artist": "Unlucky Morpheus",
      "title": "Knight of Sword"
    },
    {
      "artist": "Thousand Eyes",
      "title": "Day of Salvation"
    }
  ]
}
```

## r06 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: me recomenda música doujin, tipo arranjos de touhou

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Unlucky Morpheus",
      "title": "断罪は遍く人間の元に"
    },
    {
      "artist": "Draw the Emotional",
      "title": "Sadistic Love"
    },
    {
      "artist": "岸田教団&THE明星ロケッツ",
      "title": "明星ロケット"
    },
    {
      "artist": "IRON ATTACK!",
      "title": "Star Dust"
    },
    {
      "artist": "幽閉サテライト",
      "title": "色は匂へど 散りぬるを"
    }
  ]
}
```

## r07 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target.
  The seeds above lead: propose tracks in their stylistic space. This taste only breaks ties between tracks that already fit the seeds.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: songs similar to Ling tosite sigure

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "cinema staff",
      "title": "great escape"
    },
    {
      "artist": "HaKU",
      "title": "dye it white"
    },
    {
      "artist": "österreich",
      "title": "Munou"
    },
    {
      "artist": "sora tob sakana",
      "title": "flash"
    },
    {
      "artist": "PassCode",
      "title": "Ray"
    }
  ]
}
```

## r08 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target.
  The seeds above lead: propose tracks in their stylistic space. This taste only breaks ties between tracks that already fit the seeds.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: algo parecido com Band-Maid

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "LOVEBITES",
      "title": "When Destinies Align"
    },
    {
      "artist": "Nemophila",
      "title": "OIRAN"
    },
    {
      "artist": "Unlucky Morpheus",
      "title": "Black Pentagram"
    },
    {
      "artist": "TRIDNT",
      "title": "Survive"
    },
    {
      "artist": "Mary's Blood",
      "title": "Marionette"
    }
  ]
}
```

## r09 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target.
  The seeds above lead: propose tracks in their stylistic space. This taste only breaks ties between tracks that already fit the seeds.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: artists like Nightwish but less known

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {"artist": "Visions of Atlantis", "title": "Melancholy Angel"},
    {"artist": "Xandria", "title": "Nightfall"},
    {"artist": "Amberian Dawn", "title": "River of Tuoni"},
    {"artist": "Dark Sarah", "title": "Dance with the Dragon"},
    {"artist": "Ancient Bards", "title": "The Birth of Evil"}
  ]
}
```

## r10 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target.
  The seeds above lead: propose tracks in their stylistic space. This taste only breaks ties between tracks that already fit the seeds.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: bandas parecidas com Imperial Circus Dead Decadence

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Undead Corporation",
      "title": "Chasing the Shadow"
    },
    {
      "artist": "Unlucky Morpheus",
      "title": "Knight of Sword"
    },
    {
      "artist": "Elfensjón",
      "title": "STYX"
    },
    {
      "artist": "Thousand Leaves",
      "title": "Lost Garden"
    },
    {
      "artist": "GYZE",
      "title": "Desire"
    }
  ]
}
```

## r11 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target.
  The seeds above lead: propose tracks in their stylistic space. This taste only breaks ties between tracks that already fit the seeds.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: more stuff in the vein of BABYMETAL

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "PassCode",
      "title": "Ray"
    },
    {
      "artist": "Necronomidol",
      "title": "End of Days"
    },
    {
      "artist": "BAND-MAID",
      "title": "DICE"
    },
    {
      "artist": "Broken By The Scream",
      "title": "Gyakuten Complex"
    },
    {
      "artist": "Ironbunny",
      "title": "23 -twenty three-"
    }
  ]
}
```

## r12 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: something intense and cathartic for a late night drive

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{"tracks":[{"artist":"Ling tosite sigure","title":"abnormalize"},{"artist":"Roselia","title":"FIRE BIRD"},{"artist":"PassCode","title":"Ray"},{"artist":"Myth & Roid","title":"STYX HELIX"},{"artist":"Unlucky Morpheus","title":"Knight of Sword"}]}
```

## r13 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: músicas melancólicas com piano e vocal feminino

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{"tracks":[{"artist":"Rokudenashi","title":"Tada Koe Hitotsu"},{"artist":"TUYU","title":"Under Kids"},{"artist":"Yorushika","title":"A Hole Opened in Up My Heart"},{"artist":"Unlucky Morpheus","title":"Wings"},{"artist":"majiko","title":"Kokoronashi"}]}
```

## r14 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: upbeat energetic songs to work out to

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{"tracks": [{"artist": "PassCode", "title": "Ray"}, {"artist": "Fear, and Loathing in Las Vegas", "title": "Just Awake"}, {"artist": "BAND-MAID", "title": "DOMINATION"}, {"artist": "BABYMETAL", "title": "Road of Resistance"}, {"artist": "Polkadot Stingray", "title": "Telecaster Stripes"}]}
```

## r15 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: quero algo épico e orquestral pra estudar

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Ali Project",
      "title": "亡國覚醒カタルシス"
    },
    {
      "artist": "Yuki Kajiura",
      "title": "the world"
    },
    {
      "artist": "Unlucky Morpheus",
      "title": "籠の鳥"
    },
    {
      "artist": "Lovebites",
      "title": "Swan Song"
    },
    {
      "artist": "Elfensjón",
      "title": "Tsumi no Inori"
    }
  ]
}
```

## r16 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Exploration: leave the listener profile and seek a different musical area.
Novelty profile genres to depart from: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic".
Exploration drops tracks whose primary artist is one of the listener's core artists; never propose them: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured".
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: surprise me with something outside my usual taste

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {"artist": "Miles Davis", "title": "So What"},
    {"artist": "Cesária Évora", "title": "Sodade"},
    {"artist": "Fela Kuti", "title": "Water No Get Enemy"},
    {"artist": "Bill Evans Trio", "title": "Waltz for Debby"},
    {"artist": "Buena Vista Social Club", "title": "Chan Chan"}
  ]
}
```

## r17 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Exploration: leave the listener profile and seek a different musical area.
Novelty profile genres to depart from: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic".
Exploration drops tracks whose primary artist is one of the listener's core artists; never propose them: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured".
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: me mostra bandas novas que eu provavelmente não conheço

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Hania Rani",
      "title": "Eden"
    },
    {
      "artist": "Tinariwen",
      "title": "Sastanàqqàm"
    },
    {
      "artist": "Kokoroko",
      "title": "Abusey Junction"
    },
    {
      "artist": "Gogo Penguin",
      "title": "Hopopono"
    },
    {
      "artist": "Arooj Aftab",
      "title": "Mohabbat"
    }
  ]
}
```

## r18 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: metal bands from Finland

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Nightwish",
      "title": "Ghost Love Score"
    },
    {
      "artist": "Children of Bodom",
      "title": "Needled 24/7"
    },
    {
      "artist": "Apocalyptica",
      "title": "Not Strong Enough"
    },
    {
      "artist": "Sonata Arctica",
      "title": "FullMoon"
    },
    {
      "artist": "Wintersun",
      "title": "Time"
    }
  ]
}
```

## r19 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: rock brasileiro pesado

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {
      "artist": "Project46",
      "title": "Erro +55"
    },
    {
      "artist": "Black Pantera",
      "title": "Fogo nos Racistas"
    },
    {
      "artist": "Far From Alaska",
      "title": "Dino vs Dino"
    },
    {
      "artist": "Ego Kill Talent",
      "title": "Sublimated"
    },
    {
      "artist": "Torture Squad",
      "title": "No Fear"
    }
  ]
}
```

## r20 (N = 5)

```text
Recommend 5 tracks for this listener's request.

Listener profile — the taste this listener has established. Context for judging fit, not a request and not a restriction:
  in brief: The center is mostly Japanese-language rock, moving between melodic pop hooks and intense, guitar-led alternative rock and metal, with emotionally charged female and mixed vocals, urgent rhythms, and cathartic shifts from vulnerable to forceful. The production favors dense live-band drums and bass, theatrical or orchestral layers, and occasional precise electronic accents; gothic and symphonic metal, extreme metal, alternative-idol rock, and doujin music are meaningful sides of that core.
  genres they listen to: "j-rock", "j-pop", "alternative rock", "gothic metal", "symphonic metal", "power metal", "post-hardcore", "screamo", "metal", "death metal", "electronic"
  instruments in the music they listen to: "guitar", "electric guitar", "bass guitar", "electric bass guitar", "drums (drum set)", "piano", "keyboard", "cello", "violin", "synthesizer"
  artists they already listen to: "TOKYO TEFUTEFU", "Ave Mujica", "TK from Ling tosite sigure", "Tsukuyomi", "波羅ノ鬼", "Imperial Circus Dead Decadence", "TOGENASHI TOGEARI", "Hoshimachi Suisei", "Loose Ends", "Mygo!!!!!", "Morfonica", "Foreground Eclipse", "Asriel", "Demetori", "Not Secured" — a reference point, not a target: prefer their stylistic neighbors and other artists in the same space.
  Propose tracks that fit this taste unless the intent above asks for something else.
Listener avoids (never propose): none. Each is a genre or an artist this listener rejected for good.

Request: japanese girl bands with a rock sound

Answer with only a JSON object: {"tracks": [{"artist": "...", "title": "..."}]} holding exactly 5 tracks.
```

answer:

```text
{
  "tracks": [
    {"artist": "BAND-MAID", "title": "Choose me"},
    {"artist": "LOVEBITES", "title": "When Destinies Align"},
    {"artist": "NEMOPHILA", "title": "REVIVE"},
    {"artist": "HAGANE", "title": "Labradorite"},
    {"artist": "TRiDENT", "title": "Continue"}
  ]
}
```
