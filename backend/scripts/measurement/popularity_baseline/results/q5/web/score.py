"""Q5 web side: parse gemini web answers, fetch listeners and track existence, write web_report.md."""
import asyncio, json, re, sys
from collections import Counter
from pathlib import Path
from statistics import median
import httpx
sys.path.insert(0, str(Path(__file__).resolve().parents[6]))
from app.config import get_settings
from scripts.measurement.catalog_resolution.report import degraded
from scripts.measurement.popularity_baseline.popularity import _listeners, name_key, reference_artists
from scripts.measurement.popularity_baseline.report import midpoint_percentile, TOP_DECILE
from scripts.measurement.shared.jsonl_log import read_rows
from app.catalog.text_normalize import primary_credit

Q5 = Path(__file__).resolve().parents[1]
Q2 = Path(__file__).resolve().parents[4] / "catalog_resolution" / "results" / "q2"
OUT = Path(__file__).resolve().parent / "out"
API = "https://ws.audioscrobbler.com/2.0/"


def load_cache(name: str, saved: Path) -> dict:
    """Continues from the previous run's out/ file, else from the saved result."""
    for path in (OUT / name, saved):
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    return {}


def parse(text: str) -> tuple[str, dict]:
    model = re.search(r"^model shown:(.*)$", text, re.M).group(1).strip()
    parts = re.split(r"^## (r\d\d)\b.*$", text, flags=re.M)
    out = {}
    for rid, body in zip(parts[1::2], parts[2::2]):
        ans = body.split("answer:", 1)[1] if "answer:" in body else ""
        m = re.search(r'\{\s*"tracks"\s*:\s*\[.*?\]\s*\}', ans, re.S)
        try:
            tracks = json.loads(m.group(0))["tracks"] if m else None
        except json.JSONDecodeError:
            tracks = None
        out[rid] = {"tracks": tracks, "has_answer": "answer:" in body}
    return model, out


async def track_exists(client, artist, title):
    r = await client.get(API, params={"method": "track.getinfo", "autocorrect": 1, "format": "json",
                                      "api_key": get_settings().LASTFM_API_KEY, "artist": primary_credit(artist), "track": title})
    body = r.json()
    if "track" in body:
        return "lastfm"
    d = (await client.get("https://api.deezer.com/search", params={"q": f'artist:"{artist}" track:"{title}"'})).json()
    return "deezer" if d.get("data") else None


async def fetch(tracks):
    cache = load_cache("listeners.json", Q5 / "listeners.json")
    exist = load_cache("track_exists.json", Q5 / "web" / "track_exists.json")
    async with httpx.AsyncClient(timeout=20) as client:
        for t in tracks:
            k = name_key(t["artist"])
            if k not in cache:
                cache[k] = await _listeners(client, {"artist": primary_credit(t["artist"])})
                await asyncio.sleep(0.25)
            tk = f'{t["artist"]}|{t["title"]}'
            if tk not in exist:
                exist[tk] = await track_exists(client, t["artist"], t["title"])
                await asyncio.sleep(0.25)
    OUT.mkdir(exist_ok=True)
    (OUT / "listeners.json").write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
    (OUT / "track_exists.json").write_text(json.dumps(exist, ensure_ascii=False, indent=0), encoding="utf-8")
    return cache, exist


def stats(artists, cache, ref):
    ls = [cache.get(name_key(a), {}).get("listeners") for a in artists]
    p = [midpoint_percentile(n, ref) for n in ls if n is not None]
    unk = [a for a, n in zip(artists, ls) if n is None]
    return p, unk


def main():
    model, web = parse((Q5 / "web_prompts.md").read_text(encoding="utf-8"))
    web_tracks = [t for v in web.values() if v["tracks"] for t in v["tracks"]]
    cache, exist = asyncio.run(fetch(web_tracks))
    ref = sorted(n for a in reference_artists() if (n := cache.get("mbid:" + a["id"], {}).get("listeners")) is not None)
    counted = {(r["request_id"], r["rep"]): r for r in read_rows(Q2 / "runs.jsonl") if not degraded(r)}
    llm = {(r["request_id"], r["rep"]): r for r in read_rows(Q5 / "llm_only.jsonl") if (r["request_id"], r["rep"]) in counted}
    rids = sorted(web)
    sides = {
        "sonora": {rid: [d["artist"] for d in counted[(rid, 1)]["delivered"]] for rid in rids if (rid, 1) in counted},
        "llm_only": {rid: [t["artist"] for t in llm[(rid, 1)]["tracks"] if t["artist"]] for rid in rids if (rid, 1) in llm},
        "web": {rid: [t["artist"] for t in web[rid]["tracks"]] for rid in rids if web[rid]["tracks"]},
    }
    problems = [f"{rid}: " + ("no answer block" if not v["has_answer"] else "unparseable or empty" if v["tracks"] is None else f"{len(v['tracks'])} tracks")
                for rid, v in sorted(web.items()) if v["tracks"] is None or len(v["tracks"]) != 5]
    missing_rep1 = [rid for rid in rids if (rid, 1) not in counted]
    L = [f"# Q5 web side: gemini via Antigravity vs Sonora vs LLM API", "",
         f"model shown line: '{model}'. source: Google Antigravity agent IDE, may have used web/tools; one fresh chat per prompt, 1 run.",
         f"requests in file: {len(web)}; answer problems: {problems or 'none'}",
         f"sonora and llm_only use rep 1 only (web has 1 run); degraded sonora rows excluded as in report.md; rep1 rows missing for: {missing_rep1 or 'none'}",
         "", "## all available requests per side", "",
         "| side | requests | tracks | median percentile | share in top 10% | unknown artists |", "|---|---|---|---|---|---|"]
    for name, by in sides.items():
        p, unk = stats([a for v in by.values() for a in v], cache, ref)
        L.append(f"| {name} | {len(by)} | {len(p) + len(unk)} | {median(p):.1f} | {sum(x >= TOP_DECILE for x in p) / len(p):.1%} | {len(unk)} {sorted(Counter(unk).items()) if unk else ''} |")
    common = sorted(set.intersection(*(set(b) for b in sides.values())))
    L += ["", f"## common requests only ({len(common)}: all three sides have a row)", "",
          "| side | tracks | median percentile | share in top 10% | unknown artists |", "|---|---|---|---|---|"]
    for name, by in sides.items():
        p, unk = stats([a for r in common for a in by[r]], cache, ref)
        L.append(f"| {name} | {len(p) + len(unk)} | {median(p):.1f} | {sum(x >= TOP_DECILE for x in p) / len(p):.1%} | {len(unk)} |")
    ex = [exist[f'{t["artist"]}|{t["title"]}'] for t in web_tracks]
    invented = [f'{t["artist"]} - {t["title"]}' for t, e in zip(web_tracks, ex) if e is None]
    L += ["", "## track existence (web)", "",
          f"{len(web_tracks)} tracks checked: Last.fm track.getinfo {ex.count('lastfm')}, Deezer search only {ex.count('deezer')}, not found {len(invented)}",
          f"not found (likely invented or misspelled): {invented}",
          "", "## paired per request (median percentile, rep 1)", "", "| request | sonora | llm_only | web | web minus sonora |", "|---|---|---|---|---|"]
    diffs = []
    for rid in rids:
        m = {}
        for name, by in sides.items():
            p = stats(by[rid], cache, ref)[0] if rid in by else []
            m[name] = median(p) if p else None
        d = m["web"] - m["sonora"] if m["web"] is not None and m["sonora"] is not None else None
        if d is not None:
            diffs.append(d)
        f = lambda x: f"{x:.1f}" if x is not None else "n/a"
        L.append(f"| {rid} | {f(m['sonora'])} | {f(m['llm_only'])} | {f(m['web'])} | {f(d)} |")
    L += ["", f"paired: {len(diffs)} requests, web higher in {sum(d > 0 for d in diffs)}, lower in {sum(d < 0 for d in diffs)}, median difference {median(diffs):+.1f}"]
    (OUT / "web_report.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))


if __name__ == "__main__":
    main()
