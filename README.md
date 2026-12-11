# Song money-flow explorer (BMAT hackathon)

Upload a song or paste a YouTube link -> BMAT identifies it -> involvement map (recording, work, artist,
writers, publishers, covers, samples) -> world publishing map -> Sankey "money line" (streaming only).
Every node and figure carries its source; gaps are shown as gaps, never invented.

## Run

```
.venv/Scripts/python.exe run.py
```
Open http://127.0.0.1:8000 . Deep links: `/?song=<song_id>&view=map|graph&country=ES`.

## Keys (in `.env`, never committed)

- `BMAT_TOKEN` - BMAT hackathon API (`/v1/match`)
- `CREDITS_FM_API_KEY` - credits.fm
- `ANTHROPIC_API_KEY` - Claude research (web search)

## Data sources: what they give and what they do NOT

| Source | Provides | Does NOT provide |
|---|---|---|
| BMAT `/v1/match` (preset hendu, first 60 s) | work (title, ISWC, writer names), top recording (ISRC, popularity), closest recording (cover detection), `other_matches` (other versions; split into covers by other artists vs. other versions by the original artist) | publishers, labels, splits. `matches: []` = not in the index (valid answer, never retried) |
| credits.fm (`/v1/iswc`, `/v1/isrc`) | songwriters, IPIs, publisher chain (original publisher / sub-publisher / administrator), recording count, MLC link | record labels, collecting societies, split percentages; `/relationships` returned 0 links for every song we tested (samples come from Research) |
| `data/rates.json` | typical per-stream rates for 11 markets | actual rates for a given deal - they are typical figures, labelled as such |
| Claude research (button) | labels, sampled works, corrections - each with a URL | anything without a cited URL is shown as unverified |

Writer shares are an assumed equal split (nobody publishes split percentages); the UI says so.

## Caching

Every external response is cached on disk under `cache/`, keyed by its input (BMAT returns the same output for the
same input). Assembled songs live in `cache/songs/<song_id>.json`. Do not delete the cache before the demo.

## Demo songs (`cache/demos.json`, pre-cached)

- **original** `example` - BMAT's 60 s example of "Yesterday", The Beatles.
- **cover** `yt_1oyOVUyNisQ` - "Yesterday" by Casadilego (YouTube): BMAT's closest recording differs from the top recording -> cover; publishing still goes to Lennon/McCartney.
- **sample** `yt_rog8ou-ZepE` - "Ice Ice Baby", Vanilla Ice (YouTube): samples Queen & David Bowie "Under Pressure"; credits.fm lists Mercury, May, Taylor, Deacon and Bowie as co-writers - that is how sample owners get paid.

## History of tried links
- Every identify (YouTube link, upload, example) is saved as `cache/songs/<song_id>.json`, including "not found" results, with `identified_at` and the pasted URL; `GET /api/history` lists them newest first and survives restarts.
- Clicking a history entry only reads the disk cache (`GET /api/song/<id>`, plus `GET /api/research/<id>` when cached) - it never re-runs BMAT, credits.fm or research.
- Re-identifying the same input keeps its first `identified_at`; delete the song file to drop it from history.
