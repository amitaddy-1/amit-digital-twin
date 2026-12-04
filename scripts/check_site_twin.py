"""
check_site_twin.py — Is every post on random-walk.blog in the twin?

Reads the site's published posts and pages (same rules as ingest_site.py),
works out the vector IDs each one should have, and asks Pinecone whether
they exist. Read-only: changes nothing.

Usage:
  python scripts/check_site_twin.py
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from pinecone import Pinecone

sys.path.insert(0, str(Path(__file__).parent.parent / "ingestion"))
from ingest_site import NAMESPACE, ID_PREFIX, fetch_site, chunk_doc  # noqa: E402

load_dotenv()


def main():
    docs = sorted(fetch_site(), key=lambda d: d["date"], reverse=True)
    expected = {d["wp_id"]: (d, [c["id"] for c in chunk_doc(d)]) for d in docs}
    all_ids = [i for _, ids in expected.values() for i in ids]

    index = Pinecone(api_key=os.environ["PINECONE_API_KEY"]).Index(os.environ["PINECONE_INDEX"])
    present = set()
    for i in range(0, len(all_ids), 200):
        present |= set(index.fetch(ids=all_ids[i:i + 200], namespace=NAMESPACE).vectors.keys())

    legacy = sum(1 for page in index.list(namespace=NAMESPACE) for v in page if not v.id.startswith(ID_PREFIX))
    missing = [(d, ids) for d, ids in expected.values() if not all(i in present for i in ids)]

    print(f"\nSite items: {len(docs)}   in twin: {len(docs) - len(missing)}   missing: {len(missing)}")
    print(f"Legacy blog vectors still in index (LinkedIn export / folder): {legacy}")
    print("=" * 60)
    for d in docs[:10]:
        ok = all(i in present for i in expected[d["wp_id"]][1])
        print(f"  {'✓' if ok else '✗'}  {d['date']}  [{d['type']}]  {d['title']}")
    if missing:
        print("\nMissing:")
        for d, _ in missing:
            print(f"  ✗  {d['date']}  [{d['type']}]  {d['title']}  {d['url']}")
    print()
    sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
