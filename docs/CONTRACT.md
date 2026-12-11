# Data contract (backend <-> frontend <-> rate table)

Every node and every figure carries a `source`:
`SRC = {"name": "BMAT" | "credits.fm" | "rate table" | "Claude research", "url": str|null, "detail": str|null, "verified": bool}`
(`verified` is false only for Claude research entries that Claude could not source with a URL.)

## HTTP API (FastAPI, same origin as the page)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/` | – | `static/index.html` |
| GET | `/api/demos` | – | `[{"song_id","label","kind":"original|cover|sample"}]` – pre-cached demo songs |
| POST | `/api/identify` | multipart: `file` **or** form field `youtube` (URL or 11-char id) **or** `example=1` (BMAT's 60 s "Yesterday") | `Song` (below). Errors: HTTP 4xx/5xx with `{"error": code, "message": text}` |
| GET | `/api/song/{song_id}` | – | `Song` from disk cache, 404 if unknown |
| GET | `/api/rates` | – | contents of `data/rates.json` |
| POST | `/api/research/{song_id}` | – | `Research` (cached on disk; repeat clicks return the cache with `"cached": true`) |
| GET | `/api/research/{song_id}` | – | cached `Research` or 404 |

Identify takes 3–5 s for files and 20–30 s for YouTube (show a loading state).

## Song
```jsonc
{
  "song_id": "yt_1oyOVUyNisQ",            // or "file_<sha12>", "example"
  "input": {"kind": "file|youtube|example", "label": "song.mp3"},
  "status": "matched" | "not_found",       // not_found => "Not in the BMAT index", everything below may be null/empty
  "message": null,                          // human text for not_found / partial data
  "bmat": {"request_id": "...", "confidence": 174.0, "start": 0, "end": 60, "preset": "hendu", "source": SRC},
  "is_cover": true,
  "cover_note": "Your audio sounds most like \"Yesterday\" by Casadilego, but the work's best-known recording is by The Beatles - probably a cover. Following the work's ISWC and the original's ISRC.",
  "work": {"title": "Yesterday", "iswc": "T-010162986-0", "mlc_url": "https://portal.themlc.com/...", "source": SRC} | null,
  "recording": {"title": "Yesterday", "artist": "The Beatles", "isrc": "GBAYE0601477", "release_date": "1987-01-01",
                "spotify_popularity": 79, "vericast_popularity": 837, "source": SRC} | null,      // BMAT top_recording = the original
  "closest":   {"title": "Yesterday", "artist": "Casadilego", "source": SRC},                   // what the upload sounds like
  "master_artist": "Casadilego",            // whose recording earns the MASTER side: closest.artist if is_cover else recording.artist
  "writers": [
    {"name": "JOHN LENNON", "ipi": "00017798450", "role": "ComposerLyricist",
     "share": 0.5, "share_basis": "equal split (assumed)",
     "publishers": [{"name": "SONY/ATV TUNES LLC", "ipi": "00338164558", "role": "OriginalPublisher"}],
     // role is one of OriginalPublisher | SubPublisher | RightsAdministrator | other strings; deduplicated
     "source": SRC}
  ],
  "publishers": [{"name": "SONY/ATV TUNES LLC", "ipi": "00338164558", "role": "OriginalPublisher", "writers": ["JOHN LENNON", "PAUL JAMES MCCARTNEY"], "source": SRC}],
  "covers": {"bmat_count": 17, "items": [{"title": "Yesterday", "artist": "Star Inc.", "confidence": 64.0, "hits": 1}],
             "creditsfm_recording_count": 202, "source": SRC},
  "samples": [   // from credits.fm relationships (usually empty) or added after research
    {"relation": "samples", "title": "Under Pressure", "artist": "Queen & David Bowie", "iswc": null,
     "writers": [{"name": "FREDDIE MERCURY", "publishers": [{"name": "QUEEN MUSIC LTD", "role": "OriginalPublisher"}]}],
     "source": SRC}
  ],
  "graph": {
    "nodes": [{"id": "work", "type": "work", "label": "Yesterday", "sub": "ISWC T-010162986-0", "source": SRC}],
    // node types: recording | closest | artist | work | writer | publisher | subpublisher | administrator |
    //             cover | covers_more | sample_recording | sample_work | sample_writer | sample_publisher | label
    "links": [{"source": "writer:JOHN LENNON", "target": "work", "label": "wrote"}]
  },
  "sources": [SRC]
}
```

## Research (Claude + web search, only on button click)
```jsonc
{
  "song_id": "...", "cached": false, "model": "claude-opus-5-5",
  "global_streams": {"value": 1200000000, "platform": "Spotify", "as_of": "2026-11", "url": "https://...", "verified": true, "note": "..."} | null,
  "label": {"name": "Apple Corps / Universal Music", "url": "...", "verified": true, "note": "..."} | null,
  "artist_royalty": {"value": 0.2, "url": "...", "verified": false, "note": "..."} | null,
  "writer_shares": [{"writer": "JOHN LENNON", "share": 0.5, "url": "...", "verified": true, "note": "..."}],
  "publisher_deals": [{"publisher": "...", "writer": "...", "deal_type": "traditional|co-publishing|administration|unknown",
                       "publisher_retention_mechanical": 0.5, "publisher_retention_performance_share": 1.0,
                       "url": "...", "verified": false, "note": "..."}],
  "writer_societies": [{"writer": "...", "society": "PRS", "url": "...", "verified": true}],
  "samples": [{"title": "...", "artist": "...", "writers": ["..."], "publishers": ["..."], "url": "...", "verified": true, "note": "..."}],
  "corrections": [{"field": "label", "old": "unknown", "new": "...", "why": "...", "url": "...", "verified": true}],
  "summary": "one paragraph",
  "sources": [{"title": "...", "url": "..."}],
  "usage": {"input_tokens": 0, "output_tokens": 0, "web_searches": 0}
}
```
`verified: false` = Claude could not source it -> show as "unverified", and do NOT apply it to the money flow unless it has a URL.

## data/rates.json (typical rates, NOT this song's contract)
```jsonc
{
  "_label": "Typical rate, not this song's contract",
  "currency": "USD",
  "default_streams": 1000000,
  "global": {                                   // every leaf is a RATE = {"value": number, "basis": str, "source_url": str|null}
    "gross_per_stream":   RATE,   // gross DSP revenue per stream before the platform's cut (worldwide average)
    "platform_share":     RATE,   // share of gross the DSP keeps (~0.30)
    "master_share":       RATE,   // share of gross paid to the recording (label) side
    "publishing_share":   RATE,   // share of gross paid to the publishing side. platform+master+publishing == 1
    "artist_royalty":     RATE,   // share of label receipts paid to the artist (traditional deal)
    "mechanical_share_of_publishing": RATE,   // worldwide default split of the publishing pot into mechanical vs performance
    "society_commission_performance": RATE,   // worldwide default
    "society_commission_mechanical": RATE,
    "publisher_share_of_performance": RATE,   // society pays this share of performance to the publisher (rest = writer share, paid direct) ~0.5
    "publisher_retention_mechanical": RATE,   // publisher keeps this share of mechanicals (traditional 0.5; co-pub 0.25; admin 0.1-0.2)
    "publisher_retention_performance_share": RATE, // publisher keeps this share of the publisher share of performance (traditional 1.0; co-pub 0.5)
    "subpublisher_fee":   RATE,   // sub-publisher keeps (only applied when credits.fm lists a SubPublisher)
    "administrator_fee":  RATE    // rights administrator keeps (only when credits.fm lists a RightsAdministrator)
  },
  "countries": {           // keyed by ISO-3166 alpha-2
    "ES": {
      "name": "Spain", "iso_numeric": "724",          // iso_numeric matches world-atlas countries-110m ids (zero-padded 3-digit string)
      "gross_per_stream": RATE,
      "mechanical_share_of_publishing": RATE,
      "performance_society": {"name": "SGAE", "commission": RATE, "url": "https://www.sgae.es"},
      "mechanical_society":  {"name": "SGAE", "commission": RATE, "url": "https://www.sgae.es"},
      "notes": "..."
    }
  },
  "default_country": {"name": "Other market (not yet in rate table)", ...same shape, societies named "Local performance society" / "Local mechanical society"}
}
```

## Money model (implemented in the frontend; recomputed on every change)
Inputs: Song, rates, country (null = worldwide/global), streams N (default 1,000,000), applied research overrides.
```
G      = N * gross_per_stream(country or global)
DSP    = G * platform_share                           -> terminal "Platform (DSP) keeps"
M      = G * master_share  -> label keeps M*(1-artist_royalty) ; artist (song.master_artist) gets M*artist_royalty
P      = G * publishing_share
Pmech  = P * mech_share(country) ; Pperf = P - Pmech
perf society keeps Pperf*c_perf ; mech society keeps Pmech*c_mech
Rperf  = Pperf*(1-c_perf) ; Rmech = Pmech*(1-c_mech)
for each writer w with share s_w (equal split unless research gives real shares; normalise to 1):
  writer share of performance, paid DIRECT by the society:  Rperf*(1-pub_share_perf)*s_w  -> writer w
  publisher pot for w: Rperf*pub_share_perf*s_w + Rmech*s_w
     -> [SubPublisher node if credits.fm lists one: keeps subpublisher_fee]
     -> [RightsAdministrator node if listed: keeps administrator_fee]
     -> OriginalPublisher(s) of w (split equally if several; if none: the pot goes to the writer as "self-published")
     publisher keeps: perf part * publisher_retention_performance_share + mech part * publisher_retention_mechanical
     rest flows on to writer w
```
Sankey nodes with in > out are allowed (the difference is what that party keeps).

## Addendum (after the first real BMAT call, 16:14)
Real `/v1/match` output matches the documented shape. `other_matches` also contains OTHER RECORDINGS BY THE ORIGINAL ARTIST
(remasters, live versions), so covers are split:
```jsonc
"covers": {
  "bmat_count": 4,              // all other_matches
  "cover_count": 3,             // "how much it is covered": distinct recordings by artists other than the original artist
                                //  (other_matches by other artists, +1 for the upload itself when is_cover)
  "same_artist_count": 1,       // other versions by the original artist (not covers)
  "items": [{"title","artist","confidence","hits","same_artist": false}],
  "creditsfm_recording_count": 202, "source": SRC
}
```
Research samples may carry owners looked up on credits.fm (sample owners = writers and publishers of the sampled work):
```jsonc
"samples": [{"title","artist","writers":[str],"publishers":[str],"url","verified","note",
             "owners": {"iswc": "T-...", "writers": [{"name","ipi","publishers":[{"name","ipi","role"}]}], "source": SRC /* credits.fm */} | null}]
```
Frontend deep links (for testing and a repeatable demo): `/?song=<song_id>&view=map|graph&country=ES`.
