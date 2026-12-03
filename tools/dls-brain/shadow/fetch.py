"""Export DLS2 Loki logs as JSONL for a time range."""

import argparse
from datetime import UTC, datetime, timedelta
import json
import os
import sys
from urllib.parse import urlencode
from urllib.request import urlopen

LIMIT = 5000
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def timestamp(raw):
    at = datetime.fromisoformat(raw)
    if at.tzinfo is None:
        raise argparse.ArgumentTypeError("provide an ISO timestamp with a timezone")
    elapsed = at - EPOCH
    return ((elapsed.days * 86400 + elapsed.seconds) * 1_000_000 + elapsed.microseconds) * 1000


def query(url, start, end):
    params = urlencode({
        "query": '{job="dls2",mode="shadow"}',
        "start": start, "end": end + 1, "direction": "forward", "limit": LIMIT,
    })
    with urlopen(f"{url}?{params}", timeout=30) as response:
        payload = json.load(response)
    if payload.get("status") != "success" or payload["data"]["resultType"] != "streams":
        raise ValueError("Loki did not return streams")
    rows = []
    for item in payload["data"]["result"]:
        labels = item["stream"]
        for ts, line in item["values"]:
            rows.append({"ts": ts, "stream": labels["stream"], "labels": labels, "line": line})
    return rows


def fetch(url, start, end):
    """Loki query ranges exclude their upper nanosecond bound."""
    rows = query(url, start, end)
    if len(rows) < LIMIT:
        yield from sorted(rows, key=lambda row: int(row["ts"]))
    else:
        if start == end:
            raise ValueError("Loki result limit reached at a single timestamp")
        middle = (start + end) // 2
        yield from fetch(url, start, middle)
        yield from fetch(url, middle + 1, end)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("DLS2_LOKI_QUERY_URL"), help="Loki base or query_range URL")
    parser.add_argument("--start", type=timestamp, required=True)
    parser.add_argument("--end", type=timestamp, required=True)
    args = parser.parse_args()
    if not args.url or args.end <= args.start:
        parser.error("provide a Loki URL and a non-empty time range")
    url = args.url.rstrip("/")
    if not url.endswith("/loki/api/v1/query_range"):
        url += "/loki/api/v1/query_range"
    for row in fetch(url, args.start, args.end - 1):
        seconds, nanoseconds = divmod(int(row["ts"]), 1_000_000_000)
        at = EPOCH + timedelta(seconds=seconds)
        print(json.dumps({"ts": f"{at:%Y-%m-%dT%H:%M:%S}.{nanoseconds:09d}+00:00",
                          "stream": row["stream"], "mode": row["labels"]["mode"],
                          "line": row["line"]}), file=sys.stdout)


if __name__ == "__main__":
    main()
