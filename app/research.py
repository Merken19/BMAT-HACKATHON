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


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0) if m else text)


async def _call(client: anthropic.AsyncAnthropic, messages: list, structured: bool):
    kw = dict(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": MAX_SEARCHES}],
        messages=messages,
        output_config={"effort": "medium", **({"format": {"type": "json_schema", "schema": SCHEMA}} if structured else {})},
    )
    # server-side refusal fallback (opt-in by default for claude-opus-5-5); plain call if the beta is unavailable
    try:
        return await client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
    except (anthropic.BadRequestError, TypeError) as e:
        if "fallback" not in str(e).lower() and not isinstance(e, TypeError):
            raise
        return await client.messages.create(**kw)


async def run_research(song: dict) -> dict:
    client = anthropic.AsyncAnthropic(timeout=300, max_retries=2)
    user = ("Research this song's streaming money chain and return the JSON object.\n\n" + _song_brief(song))
    if True:
        structured = True
        messages = [{"role": "user", "content": user}]
        try:
            resp = await _call(client, messages, structured=True)
        except anthropic.BadRequestError:
            # structured output not accepted together with these tools -> ask for JSON in text
            structured = False
            messages = [{"role": "user", "content": user + "\n\nReturn ONLY a JSON object with keys: "
                         + ", ".join(SCHEMA["properties"]) + " (shapes as described; use found=false/url='' when unsourced)."}]
            resp = await _call(client, messages, structured=False)
        content = list(resp.content)
        turns = 0
        while resp.stop_reason == "pause_turn" and turns < 4:
            turns += 1
            messages = messages + [{"role": "assistant", "content": resp.content}]
            resp = await _call(client, messages, structured=structured)
            content += list(resp.content)

    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined this research request")
    text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    data = _extract_json(text)

    # sources actually returned by the search tool
    seen_urls = []
    for b in content:
        if getattr(b, "type", "") == "web_search_tool_result" and isinstance(getattr(b, "content", None), list):
            for r in b.content:
                u = getattr(r, "url", None)
                if u:
                    seen_urls.append({"title": getattr(r, "title", u), "url": u})

    def ok(url) -> bool:
        return bool(url) and str(url).startswith("http")

    def single(obj, keep):
        if not obj or not obj.get("found"):
            return None
        out = {k: obj.get(k) for k in keep}
        out["verified"] = ok(obj.get("url"))
        return out

    res = {
        "song_id": song["song_id"],
        "model": MODEL,
        "summary": data.get("summary", ""),
        "global_streams": single(data.get("global_streams"), ["value", "platform", "as_of", "url", "note"]),
        "label": single(data.get("label"), ["name", "url", "note"]),
        "artist_royalty": single(data.get("artist_royalty"), ["value", "url", "note"]),
        "writer_shares": [{**x, "verified": ok(x.get("url"))} for x in data.get("writer_shares", [])],
        "publisher_deals": [{**x, "verified": ok(x.get("url"))} for x in data.get("publisher_deals", [])],
        "writer_societies": [{**x, "verified": ok(x.get("url"))} for x in data.get("writer_societies", [])],
        "samples": [{**x, "verified": ok(x.get("url"))} for x in data.get("samples", [])],
        "corrections": [{**x, "verified": ok(x.get("url"))} for x in data.get("corrections", [])],
        "sources": data.get("sources") or seen_urls[:20],
        "search_results_seen": seen_urls[:40],
        "usage": {
            "input_tokens": resp.usage.input_tokens,
            "output_tokens": resp.usage.output_tokens,
            "web_searches": getattr(getattr(resp.usage, "server_tool_use", None), "web_search_requests", None),
            "structured_output": structured,
            "continuations": turns,
        },
    }
    return res
