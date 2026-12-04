"""
ingest_site.py — Keep the twin's blog knowledge in sync with random-walk.blog

Reads every published post (essays, Abracadabra strips, podcast episodes) and a
few key pages (About, Research, Podcast, Book, Cast) straight from the site's
WordPress REST API, and mirrors them into the Pinecone `blog` namespace.

  • Each vector ID is tied to the WordPress post ID (blog_wp_<id>_<chunk>), so an
    edited post overwrites its old version and a deleted post is removed.
  • Every chunk carries the real random-walk.blog URL, the content type
    (essay | comic | podcast | page), the category and the publish date.
  • Old vectors from the LinkedIn export / data/blog_posts/ folder are left alone
    unless you pass --purge-legacy (one time, at go-live).

SWITCHED OFF BY DEFAULT. Nothing is written to Pinecone unless:
    SITE_INGEST_ENABLED=true   (env var, e.g. in .env or a GitHub Actions variable)
or you pass --force. Without either, the script runs as a dry run.

Usage:
  python ingestion/ingest_site.py --dry-run          # fetch + chunk, print a report, write nothing
  python ingestion/ingest_site.py                    # sync (only if SITE_INGEST_ENABLED=true)
  python ingestion/ingest_site.py --force            # sync even if the switch is off
  python ingestion/ingest_site.py --purge-legacy     # also delete the old LinkedIn/folder blog vectors (go-live, once)
"""

import argparse
import html
import os
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).parent))
from ingest_blog import chunk_post, embed_in_batches  # noqa: E402  (same chunking + embedding as the folder mode)

load_dotenv()

# ── Config ────────────────────────────────────────────────────────────────────
SITE_URL = os.environ.get("SITE_URL", "https://random-walk.blog").rstrip("/")
NAMESPACE = "blog"
ID_PREFIX = "blog_wp_"
PAGE_SLUGS = ["about", "research", "podcast", "book", "cast"]   # pages worth knowing; others are navigation
CATEGORY_TYPES = {"abracadabra": "comic", "podcast": "podcast"}  # category slug → content type; default "essay"
USER_AGENT = "amit-digital-twin/1.1 (+https://random-walk.blog)"
SKIP_LINES = re.compile(r"^(also published on linkedin|subscribe|share this)", re.I)


# ── Fetching ──────────────────────────────────────────────────────────────────

def _get_all(endpoint: str, params: dict) -> list[dict]:
    """Page through a WP REST collection."""
    items, page = [], 1
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    while True:
        for attempt in range(5):                   # WordPress.com rate-limits bursts with 429
            r = session.get(f"{SITE_URL}/wp-json/wp/v2/{endpoint}",
                            params={**params, "per_page": 100, "page": page}, timeout=30)
            if r.status_code != 429:
                break
            time.sleep(int(r.headers.get("Retry-After", 10 * (attempt + 1))))
        if r.status_code == 400 and page > 1:      # past the last page
            break
        r.raise_for_status()
        batch = r.json()
        items.extend(batch)
        if page >= int(r.headers.get("X-WP-TotalPages", 1)):
            break
        page += 1
    return items


def fetch_site() -> list[dict]:
    """Return a list of {wp_id, title, url, type, category, date, paragraphs, word_count}."""
    fields = "id,link,title,content,date,modified,categories,slug"
    cats = {c["id"]: c for c in _get_all("categories", {"_fields": "id,slug,name"})}
    posts = _get_all("posts", {"status": "publish", "_fields": fields})
    pages = [p for p in _get_all("pages", {"status": "publish", "_fields": fields})
             if p["slug"] in PAGE_SLUGS]

    docs = []
    for item, kind in [(p, "post") for p in posts] + [(p, "page") for p in pages]:
        paragraphs = html_to_paragraphs(item["content"]["rendered"])
        if not paragraphs:
            continue
        cat_slugs = [cats[c]["slug"] for c in item.get("categories", []) if c in cats]
        cat_names = [html.unescape(cats[c]["name"]) for c in item.get("categories", []) if c in cats]
        ctype = "page" if kind == "page" else next(
            (CATEGORY_TYPES[s] for s in cat_slugs if s in CATEGORY_TYPES), "essay")
        docs.append({
            "wp_id": item["id"],
            "title": html.unescape(BeautifulSoup(item["title"]["rendered"], "html.parser").get_text()).strip(),
            "url": item["link"],
            "type": ctype,
            "category": ", ".join(cat_names),
            "date": item["date"][:10],
            "modified": item["modified"],
            "paragraphs": paragraphs,
            "word_count": sum(len(p.split()) for p in paragraphs),
        })
    return docs


def html_to_paragraphs(rendered: str) -> list[str]:
    """Turn rendered post HTML into clean paragraphs (keeps comic transcripts and alt text)."""
    soup = BeautifulSoup(rendered, "html.parser")
    for tag in soup.select("script, style, form, .sharedaddy, .jp-relatedposts, .wp-block-jetpack-subscriptions"):
        tag.decompose()
    out = []
    for img in soup.find_all("img"):           # strips are images: their alt text says what's in the panel
        alt = (img.get("alt") or "").strip()
        if len(alt) > 30:
            out.append(f"[Image: {alt}]")
    label = ""                                   # short .rw-label text ("Specimen 004"), prefixed to the next element
    for el in soup.find_all(["p", "li", "blockquote", "h2", "h3", "h4", "figcaption", "pre"]):
        if el.find_parent(["blockquote", "li"]) and el.name in ("p",):
            continue                             # avoid duplicating text nested in quotes/lists
        text = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if not text or SKIP_LINES.match(text):
            continue
        if "rw-label" in (el.get("class") or []) and len(text) <= 30:
            label = f"{label} · {text}" if label else text
            continue
        if label:
            text = f"{label}: {text}"
        if len(text) > 30 or el.name in ("h2", "h3"):
            out.append(text)
            label = ""
    if label:
        out.append(label)
    return out


# ── Chunking ──────────────────────────────────────────────────────────────────

def chunk_doc(doc: dict) -> list[dict]:
    """Same chunk sizes as ingest_blog.py, but stable IDs and richer metadata."""
    chunks = chunk_post({k: doc[k] for k in ("title", "url", "paragraphs", "word_count")})
    for i, c in enumerate(chunks):
        c["id"] = f"{ID_PREFIX}{doc['wp_id']}_{i}"
        c["metadata"].update({
            "chunk_index": i,
            "type": doc["type"],
            "category": doc["category"],
            "date": doc["date"],
            "modified": doc["modified"],
            "wp_id": doc["wp_id"],
        })
    return chunks


# ── Pinecone ──────────────────────────────────────────────────────────────────

def _index():
    from pinecone import Pinecone
    return Pinecone(api_key=os.environ["PINECONE_API_KEY"]).Index(os.environ["PINECONE_INDEX"])


def existing_ids(index, prefix: str | None = None) -> set[str]:
    ids = set()
    for page in index.list(prefix=prefix, namespace=NAMESPACE) if prefix else index.list(namespace=NAMESPACE):
        ids.update(item.id for item in page)
    return ids


def sync(chunks: list[dict], purge_legacy: bool):
    from openai import OpenAI
    index = _index()

    print("Embedding...")
    embeddings = embed_in_batches([c["text"] for c in chunks], OpenAI(api_key=os.environ["OPENAI_API_KEY"]))

    vectors = []
    for c, e in zip(chunks, embeddings):
        md = c["metadata"].copy()
        md["text"] = c["text"]
        vectors.append({"id": c["id"], "values": e, "metadata": md})
    for i in range(0, len(vectors), 100):
        index.upsert(vectors=vectors[i:i + 100], namespace=NAMESPACE)
    print(f"  Upserted {len(vectors)} vectors")

    # Remove vectors for posts that were deleted, unpublished or got shorter.
    keep = {v["id"] for v in vectors}
    stale = sorted(existing_ids(index, ID_PREFIX) - keep)
    if purge_legacy:
        legacy = sorted(i for i in existing_ids(index) if not i.startswith(ID_PREFIX))
        print(f"  Purging {len(legacy)} legacy blog vectors (LinkedIn export / folder)")
        stale += legacy
    for i in range(0, len(stale), 1000):
        index.delete(ids=stale[i:i + 1000], namespace=NAMESPACE)
    print(f"  Deleted {len(stale)} stale vectors")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Sync random-walk.blog into the twin's Pinecone index")
    ap.add_argument("--dry-run", action="store_true", help="Fetch and chunk only; write nothing")
    ap.add_argument("--force", action="store_true", help="Sync even if SITE_INGEST_ENABLED is not true")
    ap.add_argument("--purge-legacy", action="store_true",
                    help="Also delete blog vectors not created by this script (run once at go-live)")
    args = ap.parse_args()

    enabled = os.environ.get("SITE_INGEST_ENABLED", "").lower() == "true"
    dry = args.dry_run or not (enabled or args.force)

    print(f"Reading {SITE_URL} ...")
    docs = fetch_site()
    chunks = [c for d in docs for c in chunk_doc(d)]

    counts = {}
    for d in docs:
        counts[d["type"]] = counts.get(d["type"], 0) + 1
    print(f"  {len(docs)} items → {len(chunks)} chunks  " +
          "  ".join(f"{k}: {v}" for k, v in sorted(counts.items())))
    for d in sorted(docs, key=lambda d: d["date"], reverse=True)[:5]:
        print(f"    {d['date']}  [{d['type']}]  {d['title']}")

    if dry:
        reason = "--dry-run" if args.dry_run else "SITE_INGEST_ENABLED is not 'true'"
        print(f"\nDry run ({reason}). Nothing written to Pinecone.")
        return

    sync(chunks, purge_legacy=args.purge_legacy)
    print("Site sync complete.")


if __name__ == "__main__":
    main()
