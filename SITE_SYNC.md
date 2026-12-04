# Site sync: keeping the twin current from random-walk.blog

**Status: built, switched off.** Turn it on at go-live of the new site.

## What it does
Every night at 02:15 IST, a GitHub Action reads every published post on random-walk.blog
(essays, Abracadabra strips, podcast episodes) plus the About, Research, Podcast, Book and
Cast pages, and mirrors them into the Pinecone `blog` namespace:

- Vector IDs follow the WordPress post ID (`blog_wp_<id>_<chunk>`): edits overwrite, deletions are removed.
- Each chunk carries the real random-walk.blog link, so the twin's sources point to the site, not LinkedIn.
- Metadata adds `type` (essay | comic | podcast | page), `category` and `date`.
- Chunking and embeddings are the same as `ingest_blog.py` (≤800 words, text-embedding-3-small).
- Cost: roughly 110 chunks a night with text-embedding-3-small, well under US$0.01 per run.

Nothing else changes: `rag.py`, the book and LinkedIn namespaces, `publish.sh` and the folder mode stay as they are.

## Files
| File | Purpose |
|---|---|
| `ingestion/ingest_site.py` | Fetch the site, chunk, upsert, delete stale vectors |
| `scripts/check_site_twin.py` | Read-only check: which site posts are in the twin |
| `go-live/refresh-twin.yml` | Nightly schedule + manual "Run workflow" button. Parked here so GitHub cannot run it; moved into `.github/workflows/` at go-live (step 2 below) |

## The off switch
`ingest_site.py` writes to Pinecone only when `SITE_INGEST_ENABLED=true` (or `--force`).
Otherwise it is a dry run. The scheduled workflow is skipped until the GitHub variable
`SITE_INGEST_ENABLED` is `true`.

## Go-live checklist (after random-walk.blog points at the new site)
1. Dry run from the Mac: `python3 ingestion/ingest_site.py --dry-run`. Expect about 106 posts plus 5 pages.
2. Activate the schedule file, then push:
   `mkdir -p .github/workflows && mv go-live/refresh-twin.yml .github/workflows/ && git add .github ingestion/ingest_site.py scripts/check_site_twin.py SITE_SYNC.md && git commit -m "Nightly site sync" && git push`
3. In GitHub → Settings → Secrets and variables → Actions, add the secrets `OPENAI_API_KEY` and `PINECONE_API_KEY`.
4. In the same screen, add the variable `SITE_INGEST_ENABLED` = `true`.
5. In GitHub → Actions → "Refresh twin from website" → Run workflow, tick **purge_legacy**. This loads the
   site and removes the old LinkedIn-export and folder vectors in one pass, so nothing is duplicated.
6. Ask the twin about this week's Abracadabra strip and the latest podcast episode; its sources should link to random-walk.blog.

After that, publishing on WordPress is the whole workflow. `publish.sh` is no longer needed for blog
posts. Keep it only if you want to add something to the twin that is not on the site.

## To switch it off again
Set the GitHub variable `SITE_INGEST_ENABLED` to `false`. The index keeps whatever it last had.
