#!/usr/bin/env python3
"""Check the verified Gutenberg mirrors from THIS machine (your Mac, or the Render shell where the server runs).

    python3 tools/check_mirrors.py            # downloads two well-known books from every mirror address and says how each answered
    python3 tools/check_mirrors.py 1342 11    # or choose the book numbers
Each line is OK (served), MISS (the mirror answered: not there) or FAIL (no answer). Exit code 1 if no mirror served anything.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import source  # noqa: E402


def main(argv):
    gids = [int(a) for a in argv] or [1342, 5]          # Pride and Prejudice; the Constitution (a single-digit number lives under 0/ in the tree)
    served, first = set(), True
    for gid in gids:
        for url in source.mirror_urls(gid):
            if not first:
                time.sleep(2)                            # the same politeness as the worker: seconds between requests
            first, began = False, time.monotonic()
            try:
                raw = source.download(url, gid)
                served.add(source._host(url))
                print(f"OK    {len(raw) / 1e3:7.0f} kB  {time.monotonic() - began:5.1f} s  {url}")
            except source.SourceError as exc:
                print(f"{'MISS' if exc.permanent else 'FAIL'}  {str(exc)[:60]:60}  {url}")
    print("\nmirrors that served a book:", ", ".join(sorted(served)) or "none")
    return 0 if served else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
