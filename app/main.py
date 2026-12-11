"""Song money-flow explorer - FastAPI backend.

BMAT /v1/match identifies the audio, credits.fm adds writers / IPIs / publisher chains,
Claude (web search) researches corrections on demand. Every external response is cached
on disk, keyed by its input, so the demo is fast and repeatable.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=True)

CACHE = ROOT / "cache"
STATIC = ROOT / "static"
RATES = ROOT / "data" / "rates.json"
BMAT_API = "https://hackathon-api.bmat.me"
CFM_API = "https://api.credits.fm"
MODEL = "claude-opus-5-5"

BMAT_SEM = asyncio.Semaphore(4)   # BMAT asks teams to keep to ~4 concurrent calls
CFM_SEM = asyncio.Semaphore(3)

app = FastAPI(title="Song money-flow explorer")


# ---------------------------------------------------------------- errors
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code, self.message = status, code, message


@app.exception_handler(ApiError)
async def _api_error(_req, exc: ApiError):
    return JSONResponse(status_code=exc.status, content={"error": exc.code, "message": exc.message})


# ---------------------------------------------------------------- disk cache
def _cache_file(ns: str, key: str) -> Path:
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return CACHE / ns / f"{h}.json"


def cache_get(ns: str, key: str) -> Any | None:
    p = _cache_file(ns, key)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))["data"]
    return None


def cache_put(ns: str, key: str, data: Any) -> None:
    p = _cache_file(ns, key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"key": key, "data": data}, ensure_ascii=False, indent=1), encoding="utf-8")


def song_path(song_id: str) -> Path:
    return CACHE / "songs" / f"{song_id}.json"


def save_song(song: dict) -> None:
    p = song_path(song["song_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(song, ensure_ascii=False, indent=1), encoding="utf-8")


def load_song(song_id: str) -> dict | None:
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", song_id):
        return None
    p = song_path(song_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


# ---------------------------------------------------------------- BMAT
def _bmat_headers() -> dict:
    tok = os.getenv("BMAT_TOKEN") or os.getenv("HACKATHON_TOKEN")
    if not tok:
        raise ApiError(503, "no_bmat_token", "BMAT_TOKEN is not set in .env - add the team token (hk_...) and restart.")
    return {"Authorization": f"Bearer {tok}"}


async def _bmat_request(method: str, path: str, **kw) -> httpx.Response:
    headers = _bmat_headers()
    delays = [5, 10, 20]
    async with BMAT_SEM:
        async with httpx.AsyncClient(timeout=400) as client:
            for attempt in range(len(delays) + 1):
                r = await client.request(method, BMAT_API + path, headers=headers, **kw)
                if r.status_code in (429, 502, 503, 504) and attempt < len(delays):
                    wait = int(r.headers.get("Retry-After") or delays[attempt])
                    await asyncio.sleep(min(wait, 30))
                    continue
                return r
    raise AssertionError("unreachable")


def _raise_bmat(r: httpx.Response) -> None:
    try:
        body = r.json()
    except Exception:
        body = {}
    code = body.get("error") or f"bmat_{r.status_code}"
    msg = body.get("message") or (json.dumps(body.get("detail")) if body.get("detail") else r.text[:300])
    rid = body.get("request_id")
    raise ApiError(r.status_code if 400 <= r.status_code < 600 else 502, code,
                   f"BMAT: {msg}" + (f" (request_id {rid})" if rid else ""))


async def bmat_example_audio() -> bytes:
    p = CACHE / "bmat_audio_example.mp3"
    if p.exists():
        return p.read_bytes()
    r = await _bmat_request("GET", "/audio_example")
    if r.status_code != 200:
        _raise_bmat(r)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(r.content)
    return r.content


async def bmat_match(*, data: bytes | None = None, filename: str | None = None,
                     youtube_id: str | None = None) -> dict:
    """POST /v1/match, preset hendu, start 0, other_matches true. Cached by input."""
    src = f"yt:{youtube_id}" if youtube_id else f"sha256:{hashlib.sha256(data).hexdigest()}"
    key = f"match|hendu|start=0|other_matches=true|{src}"
    hit = cache_get("bmat", key)
    if hit is not None:
        return hit
    form = {"preset": "hendu", "start": "0", "other_matches": "true"}
    if youtube_id:
        form["youtube_id"] = youtube_id
        r = await _bmat_request("POST", "/v1/match", data=form)
    else:
        r = await _bmat_request("POST", "/v1/match", data=form,
                                files={"file": (filename or "upload.mp3", data)})
    if r.status_code != 200:
        _raise_bmat(r)
    out = r.json()
    cache_put("bmat", key, out)   # same input -> same output, incl. "not in index"
    return out


# ---------------------------------------------------------------- credits.fm
async def cfm_get(path: str) -> dict | None:
    """GET credits.fm path; cached (404 cached as None)."""
    key = f"GET {path}"
    p = _cache_file("creditsfm", key)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))["data"]
    headers = {"accept": "application/json"}
    cfm_key = os.getenv("CREDITS_FM_KEY") or os.getenv("CREDITS_FM_API_KEY")
    if cfm_key:
        headers["x-api-key"] = cfm_key
    async with CFM_SEM:
        async with httpx.AsyncClient(timeout=30) as client:
            for attempt in range(3):
                try:
                    r = await client.get(CFM_API + path, headers=headers)
                except httpx.HTTPError:
                    if attempt == 2:
                        return None
                    await asyncio.sleep(2)
                    continue
                if r.status_code == 429 and attempt < 2:
                    await asyncio.sleep(int(r.headers.get("Retry-After") or 8))
                    continue
                break
    if r.status_code == 200:
        data = r.json()
    elif r.status_code == 404:
        data = None
    else:
        return None   # transient: don't cache
    cache_put("creditsfm", key, data)
    return data


def norm_iswc(iswc: str | None) -> str | None:
    if not iswc:
        return None
    s = re.sub(r"[^0-9A-Za-z]", "", iswc).upper()
    if re.fullmatch(r"T\d{10}", s):
        return f"T-{s[1:10]}-{s[10]}"
    return iswc


# ---------------------------------------------------------------- song assembly
def SRC(name: str, url: str | None = None, detail: str | None = None, verified: bool = True) -> dict:
    return {"name": name, "url": url, "detail": detail, "verified": verified}


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


# artist names that BMAT returns in another script for the same act (seen in real output)
ARTIST_ALIASES = {"ビートルズ": "thebeatles", "beatles": "thebeatles", "ヴァニラ・アイス": "vanillaice"}


def _artist_key(s: str | None) -> str:
    raw = (s or "").strip()
    if raw in ARTIST_ALIASES:
        return ARTIST_ALIASES[raw]
    n = _norm(raw)
    return ARTIST_ALIASES.get(n, n) if n else raw.lower()


def _dedupe_pubs(pubs: list[dict]) -> list[dict]:
    seen, out = set(), []
    for p in pubs or []:
        k = (_norm(p.get("name")), p.get("role"))
        if k in seen or not p.get("name"):
            continue
        seen.add(k)
        out.append({"name": p.get("name"), "ipi": p.get("ipi"), "role": p.get("role")})
    return out


PUB_NODE_TYPE = {"OriginalPublisher": "publisher", "SubPublisher": "subpublisher",
                 "RightsAdministrator": "administrator"}


async def build_song(song_id: str, input_info: dict, bm: dict) -> dict:
    bmat_src = SRC("BMAT", BMAT_API + "/v1/match", f"preset hendu, request_id {bm.get('request_id')}")
    song: dict[str, Any] = {
        "song_id": song_id, "input": input_info, "status": "not_found", "message": None,
        "bmat": None, "is_cover": False, "cover_note": None, "work": None, "recording": None,
        "closest": None, "master_artist": None, "writers": [], "publishers": [],
        "covers": {"bmat_count": 0, "cover_count": 0, "same_artist_count": 0, "original_artist": None, "items": [],
                   "creditsfm_recording_count": None, "source": bmat_src},
        "samples": [], "graph": {"nodes": [], "links": []}, "sources": [bmat_src],
    }
    matches = bm.get("matches") or []
    if not matches:
        song["message"] = "Not in the BMAT index: BMAT analysed the first 60 s and recognised nothing (valid answer, not retried)."
        return song

    m = max(matches, key=lambda x: x.get("confidence") or 0)
    work = m.get("work") or {}
    top = m.get("top_recording") or {}
    closest = m.get("closest_recording") or {}
    iswc = norm_iswc(work.get("iswc"))
    isrc = top.get("isrc")
    song["status"] = "matched"
    song["bmat"] = {"request_id": bm.get("request_id"), "confidence": m.get("confidence"),
                    "start": m.get("start"), "end": m.get("end"), "preset": bm.get("preset", "hendu"),
                    "matches_in_clip": len(matches), "source": bmat_src}

    # credits.fm lookups in parallel
    cfm_iswc, cfm_isrc, cfm_rel = await asyncio.gather(
        cfm_get(f"/v1/iswc/{iswc}") if iswc else _none(),
        cfm_get(f"/v1/isrc/{isrc}") if isrc else _none(),
        cfm_get(f"/v1/isrc/{isrc}/relationships") if isrc else _none(),
    )
    iswc_src = SRC("credits.fm", f"{CFM_API}/v1/iswc/{iswc}", "songwriters, IPIs, publisher chain") if cfm_iswc else None
    isrc_src = SRC("credits.fm", f"{CFM_API}/v1/isrc/{isrc}", "recording credits") if cfm_isrc else None
    for s in (iswc_src, isrc_src):
        if s:
            song["sources"].append(s)

    # cover detection: closest recording by another artist than the work's top recording
    is_cover = bool(top and closest and _norm(closest.get("artist")) and _norm(top.get("artist"))
                    and _norm(closest.get("artist")) != _norm(top.get("artist")))
    song["is_cover"] = is_cover
    if is_cover:
        song["cover_note"] = (f"Your audio sounds most like \"{closest.get('title')}\" by {closest.get('artist')}, "
                              f"but the work's best-known recording is \"{top.get('title')}\" by {top.get('artist')} "
                              f"- probably a cover. Following the work's ISWC ({iswc or 'n/a'}) and the original's ISRC ({isrc or 'n/a'}). "
                              f"The master side of this upload belongs to the cover's owner; the publishing side still goes to the original writers.")

    work_title = (cfm_iswc or {}).get("song_title") or top.get("title") or closest.get("title")
    song["work"] = {"title": work_title, "iswc": iswc,
                    "mlc_url": (cfm_isrc or {}).get("mlc_portal_url"),
                    "source": iswc_src or SRC("BMAT", BMAT_API + "/v1/match", "work.iswc")} if (iswc or work) else None
    if top:
        song["recording"] = {"title": top.get("title"), "artist": top.get("artist"), "isrc": isrc,
                             "release_date": (cfm_isrc or {}).get("release_date"),
                             "spotify_popularity": top.get("spotify_popularity"),
                             "vericast_popularity": top.get("vericast_popularity"),
                             "source": SRC("BMAT", BMAT_API + "/v1/match", "top_recording (most representative recording of the work)")}
    song["closest"] = {"title": closest.get("title"), "artist": closest.get("artist"),
                       "source": SRC("BMAT", BMAT_API + "/v1/match", "closest_recording (what your audio sounds most like)")}
    song["master_artist"] = closest.get("artist") if is_cover else (top.get("artist") or closest.get("artist"))

    # writers: credits.fm work > credits.fm recording > BMAT names only
    raw = (cfm_iswc or {}).get("songwriters") or (cfm_isrc or {}).get("songwriters") or []
    wsrc = iswc_src or isrc_src
    writers = []
    if raw:
        for w in raw:
            writers.append({"name": w.get("name"), "ipi": w.get("ipi"), "role": w.get("role"),
                            "publishers": _dedupe_pubs(w.get("publishers")), "source": wsrc})
    else:
        for name in work.get("writers") or []:
            writers.append({"name": name, "ipi": None, "role": None, "publishers": [],
                            "source": SRC("BMAT", BMAT_API + "/v1/match", "work.writers (no credits.fm data)")})
    n = len(writers) or 1
    for w in writers:
        w["share"] = 1.0 / n
        w["share_basis"] = "equal split (assumed) - BMAT and credits.fm publish no split percentages"
    song["writers"] = writers

    pubs: dict[tuple, dict] = {}
    for w in writers:
        for p in w["publishers"]:
            k = (_norm(p["name"]), p.get("role"))
            e = pubs.setdefault(k, {**p, "writers": [], "source": w["source"]})
            e["writers"].append(w["name"])
    song["publishers"] = list(pubs.values())

    # covers: other_matches also hold other versions by the ORIGINAL artist (remasters, live) - split them
    others = m.get("other_matches") or []
    orig_artist = _artist_key(top.get("artist") or closest.get("artist"))
    items, cover_keys = [], set()
    for o in others:
        ok = _artist_key(o.get("artist"))
        # same act, incl. credit variants like "Puff Daddy & Faith Evans" or "Rick James, ..., M C Hammer"
        same = bool(orig_artist) and (ok == orig_artist or (len(orig_artist) >= 4 and orig_artist in ok))
        items.append({"title": o.get("title"), "artist": o.get("artist"), "confidence": o.get("confidence"),
                      "hits": o.get("hits"), "same_artist": same})
        if not same:
            cover_keys.add((_artist_key(o.get("artist")), _norm(o.get("title"))))
    cover_count = len(cover_keys)
    if is_cover and not any(k[0] == _artist_key(closest.get("artist")) for k in cover_keys):
        cover_count += 1   # the upload itself is a cover
    song["covers"] = {"bmat_count": len(others), "cover_count": cover_count,
                      "same_artist_count": sum(1 for i in items if i["same_artist"]),
                      "original_artist": top.get("artist") or closest.get("artist"),
                      "items": items,
                      "creditsfm_recording_count": (cfm_iswc or {}).get("isrc_count"),
                      "source": SRC("BMAT", BMAT_API + "/v1/match",
                                    "other_matches: other recordings in the BMAT index that matched this audio")}

    # credits.fm relationships (cover / sample / remix links between recordings)
    samples = []
    rels = (cfm_rel or {}).get("relationships") or []
    for r in rels[:10]:
        rtype = (r.get("type") or r.get("relationship") or r.get("kind") or "related")
        other = r.get("target") if isinstance(r.get("target"), dict) else r
        oisrc = other.get("isrc") or r.get("target_isrc") or r.get("source_isrc")
        if not oisrc or oisrc == isrc:
            continue
        o = await cfm_get(f"/v1/isrc/{oisrc}")
        samples.append({"relation": rtype, "isrc": oisrc,
                        "title": (o or {}).get("recording_title") or other.get("title"),
                        "artist": ", ".join((o or {}).get("artist_names") or []) or other.get("artist"),
                        "iswc": (o or {}).get("iswc"),
                        "writers": [{"name": w.get("name"), "publishers": _dedupe_pubs(w.get("publishers"))}
                                    for w in (o or {}).get("songwriters") or []],
                        "source": SRC("credits.fm", f"{CFM_API}/v1/isrc/{isrc}/relationships", rtype)})
    song["samples"] = samples
    song["relationships_checked"] = {"count": len(rels), "source": SRC("credits.fm", f"{CFM_API}/v1/isrc/{isrc}/relationships") if isrc else None}
    song["graph"] = build_graph(song)
    return song


async def _none():
    return None


def build_graph(song: dict) -> dict:
    nodes: dict[str, dict] = {}
    links: list[dict] = []

    def node(nid, ntype, label, sub, source):
        if nid not in nodes:
            nodes[nid] = {"id": nid, "type": ntype, "label": label, "sub": sub, "source": source}
        return nid

    def link(a, b, label):
        links.append({"source": a, "target": b, "label": label})

    work, rec, clo = song.get("work"), song.get("recording"), song.get("closest")
    if work:
        node("work", "work", work.get("title") or "Unknown work", f"ISWC {work.get('iswc') or 'n/a'}", work["source"])
    if rec:
        node("recording", "recording", rec.get("title"), f"ISRC {rec.get('isrc') or 'n/a'} - original / best-known recording", rec["source"])
        a = node(f"artist:{rec.get('artist')}", "artist", rec.get("artist"), "recording artist", rec["source"])
        link(a, "recording", "performs")
        if work:
            link("recording", "work", "recording of")
    if song.get("is_cover") and clo:
        node("closest", "closest", clo.get("title"), "your upload - probable cover", clo["source"])
        a = node(f"artist:{clo.get('artist')}", "artist", clo.get("artist"), "cover artist", clo["source"])
        link(a, "closest", "performs")
        if work:
            link("closest", "work", "cover of")
    # label is a known gap until research
    if rec:
        node("label", "label", "Record label: unknown", "not in BMAT or credits.fm - use Research",
             SRC("credits.fm", None, "credits.fm has no label data", verified=False))
        link("label", "closest" if song.get("is_cover") else "recording", "owns master (?)")

    for w in song.get("writers", []):
        wid = node(f"writer:{w['name']}", "writer", w["name"],
                   f"IPI {w.get('ipi') or 'n/a'} - {round(w['share'] * 100, 1)}% (assumed equal)", w["source"])
        if work:
            link(wid, "work", "wrote")
        origs = [p for p in w["publishers"] if p.get("role") == "OriginalPublisher"]
        others = [p for p in w["publishers"] if p.get("role") != "OriginalPublisher"]
        for p in origs:
            pid = node(f"pub:{_norm(p['name'])}:{p.get('role')}", "publisher", p["name"],
                       f"{p.get('role')} - IPI {p.get('ipi') or 'n/a'}", w["source"])
            link(wid, pid, "published by")
        for p in others:
            t = PUB_NODE_TYPE.get(p.get("role"), "publisher")
            pid = node(f"pub:{_norm(p['name'])}:{p.get('role')}", t, p["name"],
                       f"{p.get('role')} - IPI {p.get('ipi') or 'n/a'}", w["source"])
            if origs:
                for o in origs:
                    link(f"pub:{_norm(o['name'])}:{o.get('role')}", pid,
                         "sub-published by" if t == "subpublisher" else "administered by")
            else:
                link(wid, pid, p.get("role") or "publisher")

    cov = song.get("covers") or {}
    items = cov.get("items") or []
    target = "work" if work else ("recording" if rec else None)
    other_artist = sorted([c for c in items if not c.get("same_artist")],
                          key=lambda c: -(c.get("confidence") or 0))
    for i, c in enumerate(other_artist[:12]):
        cid = node(f"cover:{i}", "cover", c.get("artist"), f"\"{c.get('title')}\" - conf {c.get('confidence')}", cov["source"])
        if target:
            link(cid, target, "cover of")
    if len(other_artist) > 12 and target:
        node("covers_more", "covers_more", f"+{len(other_artist) - 12} more covers", "BMAT other_matches", cov["source"])
        link("covers_more", target, "covers of")
    n_same = sum(1 for c in items if c.get("same_artist"))
    if n_same and target:
        node("same_artist_versions", "covers_more",
             f"{n_same} other version{'s' if n_same > 1 else ''} by {cov.get('original_artist') or 'the original artist'}",
             "remasters / live / mixes - not covers (BMAT other_matches)", cov["source"])
        link("same_artist_versions", target, "versions of")

    for i, s in enumerate(song.get("samples", [])):
        sid = node(f"sample:{i}", "sample_recording", s.get("title"), f"{s.get('artist')} - {s.get('relation')}", s["source"])
        link("recording" if rec else "work", sid, s.get("relation") or "samples")
        for w in s.get("writers", []):
            swid = node(f"swriter:{w['name']}", "sample_writer", w["name"], "writer of sampled work", s["source"])
            link(swid, sid, "wrote")
            for p in w.get("publishers", []):
                spid = node(f"spub:{_norm(p['name'])}", "sample_publisher", p["name"], p.get("role"), s["source"])
                link(swid, spid, "published by")
    return {"nodes": list(nodes.values()), "links": links}


# ---------------------------------------------------------------- input parsing
YT_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")


def parse_youtube(s: str) -> str | None:
    s = s.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = YT_RE.search(s)
    return m.group(1) if m else None


# ---------------------------------------------------------------- routes
@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/rates")
async def rates():
    if not RATES.exists():
        raise ApiError(404, "no_rates", "data/rates.json is missing")
    return json.loads(RATES.read_text(encoding="utf-8"))


@app.get("/api/demos")
async def demos():
    p = CACHE / "demos.json"
    items = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    return [d for d in items if song_path(d["song_id"]).exists()]


@app.get("/api/song/{song_id}")
async def get_song(song_id: str):
    s = load_song(song_id)
    if not s:
        raise ApiError(404, "unknown_song", f"No cached song {song_id}")
    return s


async def identify_core(*, file: bytes | None = None, filename: str | None = None,
                        youtube: str | None = None, example: bool = False) -> dict:
    if example:
        data = await bmat_example_audio()
        song_id, info = "example", {"kind": "example", "label": "BMAT audio example (60 s of \"Yesterday\")"}
        bm = await bmat_match(data=data, filename="audio_example.mp3")
    elif youtube:
        yid = parse_youtube(youtube)
        if not yid:
            raise ApiError(422, "invalid_youtube", "Could not find an 11-character YouTube video id in that link.")
        song_id, info = f"yt_{yid}", {"kind": "youtube", "label": f"YouTube {yid}", "youtube_id": yid}
        bm = await bmat_match(youtube_id=yid)
    elif file:
        if len(file) > 20 * 1024 * 1024:
            raise ApiError(413, "too_large", "BMAT accepts files up to 20 MB.")
        song_id = f"file_{hashlib.sha256(file).hexdigest()[:12]}"
        info = {"kind": "file", "label": filename or "upload"}
        bm = await bmat_match(data=file, filename=filename)
    else:
        raise ApiError(422, "one_source", "Send an audio file, a YouTube link, or example=1.")
    if youtube and info.get("kind") == "youtube" and re.match(r"https?://", youtube):
        info["url"] = youtube
    song = await build_song(song_id, info, bm)
    try:   # keep the first time this input was tried (history order survives re-identify)
        prev = load_song(song_id) or {}
    except Exception:
        prev = {}
    song["identified_at"] = prev.get("identified_at") or datetime.now().isoformat(timespec="seconds")
    save_song(song)
    return song


@app.post("/api/identify")
async def identify(file: UploadFile | None = File(None), youtube: str | None = Form(None),
                   example: str | None = Form(None)):
    data = await file.read() if file is not None else None
    return await identify_core(file=data or None, filename=file.filename if file else None,
                               youtube=(youtube or "").strip() or None,
                               example=str(example or "").lower() in ("1", "true", "yes"))


@app.get("/api/history")
async def history():
    """Every song ever identified through the site (cache/songs/*.json), newest first.
    Reads the disk cache only - opening an entry never runs the pipeline."""
    out = []
    for p in (CACHE / "songs").glob("*.json"):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
            sid = s.get("song_id") or p.stem
            inp = s.get("input") or {}
            kind = inp.get("kind") or ("example" if sid == "example" else "file")
            link = None
            if kind == "youtube":
                yid = inp.get("youtube_id") or sid.removeprefix("yt_")
                link = inp.get("url") or f"https://www.youtube.com/watch?v={yid}"
            first = lambda *ks: next((v for v in ks if v), None)  # noqa: E731
            w, r, c = (s.get("work") or {}), (s.get("recording") or {}), (s.get("closest") or {})
            out.append({
                "song_id": sid, "kind": kind, "label": inp.get("label") or sid, "link": link,
                "status": s.get("status"),
                "title": first(w.get("title"), r.get("title"), c.get("title")),
                "artist": first(s.get("master_artist"), r.get("artist")),
                "is_cover": bool(s.get("is_cover")),
                "identified_at": s.get("identified_at")
                    or datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                "has_research": _cache_file("research", f"research|{MODEL}|{sid}").exists(),
            })
        except Exception:
            continue
    out.sort(key=lambda e: e["identified_at"] or "", reverse=True)
    return out


# research lives in research.py to keep this file readable
from app.research import normalise_research, run_research  # noqa: E402


@app.get("/api/research/{song_id}")
async def get_research(song_id: str):
    hit = cache_get("research", f"research|{MODEL}|{song_id}")
    if hit is None:
        raise ApiError(404, "no_research", "Not researched yet")
    return {**normalise_research(hit), "cached": True}


@app.post("/api/research/{song_id}")
async def post_research(song_id: str):
    key = f"research|{MODEL}|{song_id}"
    hit = cache_get("research", key)
    if hit is not None:
        return {**normalise_research(hit), "cached": True}
    song = load_song(song_id)
    if not song:
        raise ApiError(404, "unknown_song", f"No cached song {song_id}")
    if song.get("status") != "matched":
        raise ApiError(400, "not_matched", "Only identified songs can be researched.")
    res = await run_research(song)
    cache_put("research", key, res)
    return {**res, "cached": False}


app.mount("/static", StaticFiles(directory=STATIC), name="static")
