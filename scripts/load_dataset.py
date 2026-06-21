#!/usr/bin/env python3
"""Load a search-query dataset into the SQLite primary store.

The store expects rows of (query, count). Two sources are supported:

0. Norvig n-gram frequencies  (``--source norvig``)  ** recommended **
   Peter Norvig's word/phrase frequency lists derived from the Google Web
   Trillion Word Corpus. Tab-separated ``phrase<TAB>count`` lines. No login,
   ~5 MB. Works for both files:
       count_2w.txt - ~250k two-word phrases (realistic typeahead queries)
       count_1w.txt - ~333k single words
   Download (no account needed):
       curl -O https://norvig.com/ngrams/count_2w.txt
   then: python scripts/load_dataset.py --source norvig --input count_2w.txt --reset

1. Wikimedia pageviews  (``--source wikimedia``)
   A real, freely downloadable, open-source dataset. Each hourly file has lines:

       en Apple 1234 0
       <domain> <page_title> <view_count> <bytes>

   We keep the English ('en') domain, treat the page title as a "search query"
   and its view count as the popularity count. This easily exceeds the 100,000
   row minimum. Download one file (no login required) from:

       https://dumps.wikimedia.org/other/pageviews/

   e.g.  curl -O https://dumps.wikimedia.org/other/pageviews/2024/2024-01/pageviews-20240101-100000.gz
   then: python scripts/load_dataset.py --source wikimedia --input pageviews-20240101-100000.gz

2. Generic CSV  (``--source csv``)
   A file with a header ``query,count`` (or just ``query`` lines; missing
   counts default to 1 and are aggregated). Lets you plug in any other dataset.

Cleaning applied: titles/queries are lower-cased and trimmed; namespaced or
non-text Wikimedia titles (Special:, File:, Main_Page, etc.) are dropped;
counts for duplicate normalized queries are summed.
"""
import argparse
import csv
import gzip
import io
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.datastore import DataStore  # noqa: E402

# A "reasonable text query": letters/digits/spaces/&'-, length 2..60.
VALID = re.compile(r"^[a-z0-9][a-z0-9 &'\-]{1,59}$")
WIKI_SKIP_PREFIXES = (
    "special:", "file:", "help:", "category:", "template:", "wikipedia:",
    "portal:", "talk:", "user:", "draft:", "module:", "mediawiki:",
)


def _open(path):
    if path.endswith(".gz"):
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8", errors="ignore")
    return open(path, "r", encoding="utf-8", errors="ignore")


def clean(text):
    text = text.replace("_", " ").strip().lower()
    text = re.sub(r"\s+", " ", text)
    if any(text.startswith(p) for p in WIKI_SKIP_PREFIXES):
        return None
    if text in ("main page", "-", ""):
        return None
    if not VALID.match(text):
        return None
    return text


def parse_wikimedia(path):
    with _open(path) as fh:
        for line in fh:
            parts = line.split(" ")
            if len(parts) < 3:
                continue
            domain, title, count = parts[0], parts[1], parts[2]
            if domain != "en":
                continue
            q = clean(title)
            if not q:
                continue
            try:
                yield q, int(count)
            except ValueError:
                continue


def parse_norvig(path):
    """Tab-separated 'phrase<TAB>count' (Norvig count_1w.txt / count_2w.txt)."""
    with _open(path) as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            q = clean(parts[0])
            if not q:
                continue
            try:
                yield q, int(parts[1])
            except ValueError:
                continue


def parse_csv(path):
    with _open(path) as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
        has_count = header and len(header) >= 2 and header[1].strip().lower() == "count"
        # If the header was actually data, replay it.
        if header and not (header[0].strip().lower() == "query"):
            rows = [header] + list(reader)
        else:
            rows = list(reader)
        for row in rows:
            if not row:
                continue
            q = clean(row[0])
            if not q:
                continue
            count = 1
            if has_count and len(row) >= 2:
                try:
                    count = int(row[1])
                except ValueError:
                    count = 1
            yield q, count


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["norvig", "wikimedia", "csv"], required=True)
    ap.add_argument("--input", required=True, help="path to the dataset file (.gz ok)")
    ap.add_argument("--db", default=os.environ.get("DB_PATH", "data/typeahead.db"))
    ap.add_argument("--limit", type=int, default=0,
                    help="keep only the top-N queries by count (0 = keep all)")
    ap.add_argument("--min-count", type=int, default=1,
                    help="drop queries whose aggregated count is below this")
    ap.add_argument("--reset", action="store_true",
                    help="delete the DB file before loading")
    args = ap.parse_args()

    if args.reset and os.path.exists(args.db):
        os.remove(args.db)
        print("Removed existing DB:", args.db)

    os.makedirs(os.path.dirname(args.db) or ".", exist_ok=True)

    parsers = {"norvig": parse_norvig, "wikimedia": parse_wikimedia, "csv": parse_csv}
    parser = parsers[args.source]
    print("Reading + aggregating from %s (%s) ..." % (args.input, args.source))
    counts = Counter()
    for q, c in parser(args.input):
        counts[q] += c
    print("Distinct queries found: %d" % len(counts))

    items = [(q, c) for q, c in counts.items() if c >= args.min_count]
    if args.limit > 0:
        items.sort(key=lambda x: x[1], reverse=True)
        items = items[: args.limit]
    print("Queries after min-count/limit filters: %d" % len(items))

    store = DataStore(args.db)
    loaded = store.bulk_load(items)
    total = store.row_count()
    store.close()
    print("Loaded %d rows. Store now holds %d distinct queries." % (loaded, total))
    if total < 100000:
        print("NOTE: below the 100,000-row minimum. Use a larger pageviews file "
              "or drop --limit / lower --min-count.")


if __name__ == "__main__":
    main()
