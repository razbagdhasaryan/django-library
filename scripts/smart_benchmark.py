"""Offline benchmark of the ML component, not HTTP or database throughput."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from statistics import median
from time import perf_counter
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.smart_rank import Document, content_index  # noqa: E402


def run(count, workers, requests):
    topics = [('Science', 'astronomy planets cosmos'), ('Fiction', 'mystery crime detective'),
              ('Science', 'software programming coding'), ('Finance', 'money economics finance'),
              ('History', 'ancient historical history'), ('Fantasy', 'magic wizard fantasy')]
    docs = tuple(Document(i + 1, f'Title {i}', f'Author {i % 100}', *topics[i % len(topics)]) for i in range(count))
    start = perf_counter()
    index = content_index(docs)
    cold = perf_counter() - start
    queries = ('astronomy', 'detective', 'programming', 'финансы', 'history', 'magic')

    def one(i):
        t = perf_counter()
        result = index.search(queries[i % len(queries)])
        if not result:
            raise RuntimeError('Unexpected empty synthetic search')
        return (perf_counter() - t) * 1000

    start = perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        durations = list(pool.map(one, range(requests)))
    elapsed = perf_counter() - start
    ordered = sorted(durations)
    return {'documents': count, 'workers': workers, 'queries': requests,
            'cold_fit_seconds': round(cold, 3), 'elapsed_seconds': round(elapsed, 3),
            'median_ms': round(median(durations), 3), 'p95_ms': round(ordered[max(0, int(.95 * len(ordered) + .9999) - 1)], 3),
            'errors': 0, 'scope': 'synthetic ML in-process only; not HTTP/DB/production load'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--documents', type=int, default=2000)
    parser.add_argument('--workers', type=int, default=8)
    parser.add_argument('--queries', type=int, default=200)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if not (10 <= args.documents <= 5000 and 1 <= args.workers <= 32 and 1 <= args.queries <= 5000):
        parser.error('Use 10–5000 documents, 1–32 workers, 1–5000 queries')
    report = json.dumps(run(args.documents, args.workers, args.queries), indent=2)
    print(report)
    if args.output:
        args.output.write_text(report + '\n', encoding='utf-8')
