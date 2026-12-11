"""'Research this song' - one Claude call with web search, only on click.

Returns sourced corrections (label, real splits, publisher deals, samples) plus a global
streaming figure. Entries without a URL are marked unverified and are not applied.
"""
from __future__ import annotations

import json
import re

import anthropic

MODEL = "claude-opus-5-5"
MAX_SEARCHES = 8

_str = {"type": "string"}
_num = {"type": "number"}
_bool = {"type": "boolean"}


def _obj(props: dict) -> dict:
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def _arr(item: dict) -> dict:
    return {"type": "array", "items": item}


SCHEMA = _obj({
    "summary": _str,
    "global_streams": _obj({"found": _bool, "value": _num, "platform": _str, "as_of": _str, "url": _str, "note": _str}),
    "label": _obj({"found": _bool, "name": _str, "url": _str, "note": _str}),
    "artist_royalty": _obj({"found": _bool, "value": _num, "url": _str, "note": _str}),
    "writer_shares": _arr(_obj({"writer": _str, "share": _num, "url": _str, "note": _str})),
    "publisher_deals": _arr(_obj({
        "publisher": _str, "writer": _str,
        "deal_type": {"type": "string", "enum": ["traditional", "co-publishing", "administration", "unknown"]},
        "publisher_retention_mechanical": _num, "publisher_retention_performance_share": _num,
        "url": _str, "note": _str})),
    "writer_societies": _arr(_obj({"writer": _str, "society": _str, "url": _str})),
    "samples": _arr(_obj({"title": _str, "artist": _str, "writers": _arr(_str), "publishers": _arr(_str),
                          "url": _str, "note": _str})),
    "corrections": _arr(_obj({"field": _str, "old": _str, "new": _str, "why": _str, "url": _str})),
    "sources": _arr(_obj({"title": _str, "url": _str})),
})

SYSTEM = """You research music-rights metadata for a demo shown to music-rights professionals (BMAT).
An invented label, publisher, split or number is worse than a gap. Rules:
- Use web search. Every value you report must come from a page you actually found; put that page's URL in `url`.
- If you cannot source something, leave it out (or set found=false / url="") - do not guess.
- Streaming only (no radio, live or sync).
- global_streams: the song's best documented global on-demand streaming count (e.g. Spotify play count of the main recording, from Spotify, Kworb, Chartmasters or a press source) with as_of date.
- label: who owns/releases the master of the recording that earns the master side (the cover's label if the upload is a cover).
- writer_shares: only real, published percentage splits of the work (0-1).
- publisher_deals: only if a source states the deal type or current publisher/administrator (e.g. catalogue acquired by another publisher). Retentions are typical for the stated deal type: traditional 0.5 / 1.0, co-publishing 0.25 / 0.5, administration 0.15 / 0.15.
- samples: works this recording samples or interpolates, with the sampled work's writers and publishers.
- corrections: compare with the metadata given (from BMAT and credits.fm) and list every difference you can source, with why.
Be concise; keep `summary` to 2-4 sentences."""


def _song_brief(song: dict) -> str:
    rec, clo, work = song.get("recording") or {}, song.get("closest") or {}, song.get("work") or {}
    lines = [
        f"Work: \"{work.get('title')}\" ISWC {work.get('iswc')}",
        f"Original / best-known recording: \"{rec.get('title')}\" by {rec.get('artist')}, ISRC {rec.get('isrc')}, release {rec.get('release_date')}",
    ]
    if song.get("is_cover"):
        lines.append(f"The uploaded audio is probably a COVER: closest recording \"{clo.get('title')}\" by {clo.get('artist')}. "
                     f"Research the label of this cover recording for the master side; publishing belongs to the original work.")
    lines.append("Writers and publishers according to credits.fm (shares unknown, assumed equal):")
    for w in song.get("writers", []):
        pubs = "; ".join(f"{p['name']} ({p.get('role')})" for p in w.get("publishers", [])) or "no publisher on file"
        lines.append(f"- {w['name']} (IPI {w.get('ipi')}): {pubs}")
    lines.append("Record label: unknown (not in BMAT or credits.fm).")
    lines.append(f"Other versions matched by BMAT: {(song.get('covers') or {}).get('bmat_count')}")
    return "\n".join(lines)


def _extract_json(blocks: list) -> dict:
    """Parse the JSON answer. With web search there may be prose text blocks before the JSON."""
    texts = [b.text for b in blocks if getattr(b, "type", "") == "text"]
    candidates = ["".join(texts)] + texts[::-1]
    for t in candidates:
        t = t.strip()
        if t.startswith("```"):
            t = re.sub(r"^```(?:json)?|```$", "", t, flags=re.M).strip()
        try:
            return json.loads(t)
        except ValueError:
            pass
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except ValueError:
                pass
    raise ValueError("no JSON object in Claude's answer")


async def _call(client: anthropic.AsyncAnthropic, messages: list, structured: bool):
    out_cfg = {"effort": "medium"}
    if structured:
        out_cfg["format"] = {"type": "json_schema", "schema": SCHEMA}
    return await client.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": MAX_SEARCHES}],
        messages=messages,
        output_config=out_cfg,
    )


# USD prices for the honest usage estimate
PRICE_IN, PRICE_OUT, PRICE_SEARCH = 4 / 1e6, 20 / 1e6, 10 / 1000


def _norm(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", "", (t or "").lower())
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


async def sample_owners(title: str, artist: str = "", writers: list | None = None) -> dict | None:
    """Writers/publishers of a sampled work from credits.fm, or None when no confident match (never guess).

    Many works share a title, so a candidate is only accepted when one of its songwriters shares a
    surname with the writers Claude sourced or with the sampled artist's name."""
    from urllib.parse import quote_plus
    from app.main import cfm_get  # lazy: app.main imports this module

    if not title:
        return None
    expected = {_norm(w).split()[-1] for w in (writers or []) if _norm(w)}
    expected |= {t for t in _norm(artist).split() if len(t) >= 4 and t not in {"with", "feat", "featuring"}}
    expected = {t for t in expected if len(t) >= 3}
    if not expected:
        return None
    # credits.fm 308-redirects to the lower-case, "+"-encoded query; send that form directly
    found = await cfm_get("/v1/search?q=" + quote_plus(f"{title} {artist}".strip().lower()))
    if not found or not (found.get("songs") or {}).get("items"):
        found = await cfm_get("/v1/search?q=" + quote_plus(title.strip().lower()))
    items = (((found or {}).get("songs") or {}).get("items")) or []
    want = _norm(title)
    hits = sorted((x for x in items if x.get("iswc") and _norm(x.get("title", "")) == want),
                  key=lambda x: -(x.get("isrc_count") or 0))
    for cand in hits[:5]:
        iswc = cand["iswc"]
        work = await cfm_get(f"/v1/iswc/{iswc}")
        if not work or not work.get("songwriters"):
            continue
        names = {t for w in work["songwriters"] for t in _norm(w.get("name", "")).split()}
        if not names & expected:
            continue
        out_writers = [{"name": w.get("name"), "ipi": w.get("ipi"), "role": w.get("role"),
                        "publishers": [{"name": p.get("name"), "ipi": p.get("ipi"), "role": p.get("role")}
                                       for p in (w.get("publishers") or [])]}
                       for w in work["songwriters"]]
        return {"iswc": iswc, "title": work.get("song_title") or cand.get("title"), "writers": out_writers,
                "source": {"name": "credits.fm", "url": f"https://api.credits.fm/v1/iswc/{iswc}",
                           "detail": "writers and publishers of the sampled work", "verified": True}}
    return None


async def run_research(song: dict) -> dict:
    client = anthropic.AsyncAnthropic(timeout=600, max_retries=1)
    user = ("Research this song's streaming money chain and return the JSON object.\n\n" + _song_brief(song))
    structured = True
    messages = [{"role": "user", "content": user}]
    try:
        resp = await _call(client, messages, structured=True)
    except anthropic.BadRequestError:
        # structured output not accepted together with web search -> ask for JSON in text
        structured = False
        messages = [{"role": "user", "content": user + "\n\nReturn ONLY a JSON object (no prose) with keys: "
                     + ", ".join(SCHEMA["properties"]) + ". Shapes:\n" + json.dumps(SCHEMA["properties"])
                     + "\nUse found=false / url='' when unsourced."}]
        resp = await _call(client, messages, structured=False)
    responses = [resp]
    turns = 0
    while resp.stop_reason == "pause_turn" and turns < 4:
        turns += 1
        messages = messages + [{"role": "assistant", "content": resp.content}]
        resp = await _call(client, messages, structured=structured)
        responses.append(resp)
    content = [b for r in responses for b in r.content]

    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this research request")
    data = _extract_json(resp.content)

    # sources actually returned by the search tool
    seen_urls = []
    for b in content:
        if getattr(b, "type", "") == "web_search_tool_result" and isinstance(getattr(b, "content", None), list):
            for r in b.content:
                u = getattr(r, "url", None)
                if u and u not in {x["url"] for x in seen_urls}:
                    seen_urls.append({"title": getattr(r, "title", None) or u, "url": u})

    def ok(url) -> bool:
        return bool(url) and str(url).startswith("http")

    def single(obj, keep):
        if not obj or not obj.get("found"):
            return None
        out = {k: obj.get(k) for k in keep}
        out["verified"] = ok(obj.get("url"))
        return out

    samples = [{**x, "verified": ok(x.get("url"))} for x in data.get("samples", [])]
    for smp in samples:
        try:
            smp["owners"] = await sample_owners(smp.get("title", ""), smp.get("artist", ""), smp.get("writers"))
        except Exception:  # enrichment is optional; a gap beats a crash
            smp["owners"] = None

    tin = sum(r.usage.input_tokens or 0 for r in responses)
    tout = sum(r.usage.output_tokens or 0 for r in responses)
    nsearch = sum((getattr(getattr(r.usage, "server_tool_use", None), "web_search_requests", 0) or 0)
                  for r in responses)
    return normalise_research({
        "song_id": song["song_id"],
        "model": MODEL,
        "summary": data.get("summary", ""),
        "global_streams": single(data.get("global_streams"), ["value", "platform", "as_of", "url", "note"]),
        "label": single(data.get("label"), ["name", "url", "note"]),
        "artist_royalty": single(data.get("artist_royalty"), ["value", "url", "note"]),
        "writer_shares": [{**x, "verified": ok(x.get("url"))} for x in data.get("writer_shares", [])],
        "publisher_deals": [{**x, "verified": ok(x.get("url")),
                             # no stated deal type -> no retention figure (0 would read as "keeps nothing")
                             **({"publisher_retention_mechanical": None, "publisher_retention_performance_share": None}
                                if x.get("deal_type") == "unknown" else {})}
                            for x in data.get("publisher_deals", [])],
        "writer_societies": [{**x, "verified": ok(x.get("url"))} for x in data.get("writer_societies", [])],
        "samples": samples,
        "corrections": [{**x, "verified": ok(x.get("url"))} for x in data.get("corrections", [])],
        "sources": [x for x in (data.get("sources") or []) if ok(x.get("url"))] or seen_urls[:20],
        "search_results_seen": seen_urls[:40],
        "usage": {
            "input_tokens": tin,
            "output_tokens": tout,
            "web_searches": nsearch,
            "estimated_cost_usd": round(tin * PRICE_IN + tout * PRICE_OUT + nsearch * PRICE_SEARCH, 4),
            "structured_output": structured,
            "continuations": turns,
        },
    })


def _norm_url(u) -> str:
    """lower-case host, no 'www.', no fragment, no trailing slash (for comparing URLs)."""
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(u).strip())
    except ValueError:
        return ""
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = p.path.rstrip("/")
    return f"{host}{path}" + (f"?{p.query}" if p.query else "")


def normalise_research(res: dict | None) -> dict | None:
    """'verified' = the entry's URL is one the web_search tool actually returned in that call.
    Applied to fresh and cached results at read time (cache files are not rewritten)."""
    if not isinstance(res, dict):
        return res
    res = dict(res)
    seen = {_norm_url(x.get("url") if isinstance(x, dict) else x) for x in (res.get("search_results_seen") or [])}
    seen.discard("")

    def mark(e):
        if not isinstance(e, dict):
            return e
        e = dict(e)
        url = e.get("url")
        if not (url and str(url).startswith("http")):
            e["verified"], e["verification"] = False, "no url"
        elif _norm_url(url) in seen:
            e["verified"], e["verification"] = True, "url returned by web search"
        else:
            e["verified"], e["verification"] = False, "cited, not confirmed"
        return e

    for k in ("global_streams", "label", "artist_royalty"):
        if res.get(k):
            res[k] = mark(res[k])
    for k in ("writer_shares", "publisher_deals", "writer_societies", "samples", "corrections"):
        res[k] = [mark(x) for x in (res.get(k) or [])]
    for d in res["publisher_deals"]:
        if isinstance(d, dict) and d.get("deal_type") in (None, "", "unknown"):
            d["publisher_retention_mechanical"] = None
            d["publisher_retention_performance_share"] = None
    return res
