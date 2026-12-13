"""Isolated, serial Django Client catalogue probe; it is not a load or HTTP-assets test."""
import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import time

PROJECT = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--output', type=Path, help='Save samples and SQL to a new JSON file.')
OUTPUT = parser.parse_args().output
if OUTPUT and OUTPUT.exists():
    parser.error('The output file already exists. Choose a new path.')
sys.path.insert(0, str(PROJECT))
os.environ['DJANGO_SETTINGS_MODULE'] = 'library.settings'
os.environ['DJANGO_DEBUG'] = 'True'
os.environ['DJANGO_ALLOWED_HOSTS'] = 'testserver,localhost,127.0.0.1'
os.environ['DB_NAME'] = ''
os.environ['DEMO_MODE'] = 'True'
os.environ['DISCOVERY_ENABLED'] = 'False'
os.environ['DJANGO_SECRET_KEY'] = 'isolated-catalogue-probe-' + os.urandom(32).hex()


def isbn_for(index):
    body = '978' + f'{100000000 + index:09d}'
    checksum = (-sum(int(c) * (1 if position % 2 == 0 else 3) for position, c in enumerate(body))) % 10
    return body + str(checksum)


with tempfile.TemporaryDirectory(prefix='folio_scale_') as temporary:
    os.environ['DB_SQLITE_PATH'] = str(Path(temporary) / 'catalogue.sqlite3')
    import django
    django.setup()
    from django.core.management import call_command
    from django.db import connection
    from django.test import Client
    from django.test.utils import CaptureQueriesContext
    from core.models import Book, BookCopy, Publisher
    from core.isbn import normalize_isbn

    assert connection.vendor == 'sqlite'
    call_command('migrate', verbosity=0, interactive=False)
    publisher = Publisher.objects.create(name='Synthetic catalogue probe')
    languages = [item[0] for item in Book.LANGUAGE_CHOICES]
    genres = [item[0] for item in Book.GENRE_CHOICES]
    start = time.perf_counter()
    books = Book.objects.bulk_create([
        Book(title=(f'Թեստային գիրք {index:05d}' if index % 3 == 0 else f'Folio scale title {index:05d}'),
             author=f'Synthetic Author {index % 400:03d}', publisher=publisher,
             publication_year=1950 + index % 76, language=languages[index % len(languages)],
             genre=genres[index % len(genres)], page_count=100 + index % 600,
             description='Synthetic data used only for an isolated catalogue read probe.',
             isbn=isbn_for(index), edition='Probe edition')
        for index in range(10000)
    ], batch_size=500)
    BookCopy.objects.bulk_create([
        BookCopy(book=book, barcode=f'PROBE-{book.pk:05d}-{number}',
                 location=f'Synthetic shelf {book.pk % 100:03d}',
                 status='damaged' if number == 3 else 'available')
        for book in books for number in (1, 2, 3)
    ], batch_size=500)
    seed_seconds = time.perf_counter() - start
    assert normalize_isbn(isbn_for(9999)) == isbn_for(9999)
    assert Book.objects.count() == 10000 and BookCopy.objects.count() == 30000

    client = Client(HTTP_ACCEPT_LANGUAGE='en')
    cases = [
        ('home', '/', {}),
        ('catalogue_default', '/explore/', {}),
        ('broad_search', '/explore/', {'q': 'Folio'}),
        ('specific_title_search', '/explore/', {'q': 'Folio scale title 09998'}),
        ('unicode_title_uppercase', '/explore/', {'q': 'ԹԵՍՏԱՅԻՆ ԳԻՐՔ 09999'}),
        ('isbn_search', '/explore/', {'q': isbn_for(9999)}),
        ('filters_and_year_sort', '/explore/', {'genre': 'Fiction', 'language': 'English', 'available': '1', 'sort': 'year-new'}),
        ('title_sort', '/explore/', {'sort': 'title'}),
        ('late_page', '/explore/', {'page': '400'}),
        ('local_suggestions', '/explore/', {'suggest': '1', 'q': 'Synthetic Author 023'}),
        ('typo_suggestions', '/explore/', {'suggest': '1', 'q': 'Synthetc'}),
    ]
    results = []
    for label, path, params in cases:
        if path == '/explore/':
            params = {'source': 'local', **params}
        for _ in range(2):
            response = client.get(path, params)
            assert response.status_code == 200, (label, response.status_code)
        milliseconds, query_counts, snapshots = [], [], []
        for repetition in range(5):
            start = time.perf_counter()
            with CaptureQueriesContext(connection) as queries:
                response = client.get(path, params)
                _ = response.content
            milliseconds.append((time.perf_counter() - start) * 1000)
            assert response.status_code == 200, (label, response.status_code)
            query_counts.append(len(queries))
            if repetition == 0:
                snapshots = [{'time_ms': round(float(q['time']) * 1000, 3), 'sql': q['sql']} for q in queries]
        mutations = [q['sql'] for q in snapshots if q['sql'].lstrip().split(' ', 1)[0].upper() in ('INSERT', 'UPDATE', 'DELETE', 'REPLACE')]
        assert not mutations, (label, mutations)
        if label in ('unicode_title_uppercase', 'isbn_search'):
            assert 'Թեստային գիրք 09999'.encode() in response.content, label
        if label.endswith('suggestions'):
            assert 1 <= len(response.json()['suggestions']) <= 6, label
        result = {'case': label, 'path': path, 'params': params,
                  'status': response.status_code,
                  'median_ms': round(statistics.median(milliseconds), 3),
                  'min_ms': round(min(milliseconds), 3), 'max_ms': round(max(milliseconds), 3),
                  'samples_ms': [round(value, 3) for value in milliseconds],
                  'query_counts': query_counts, 'queries': snapshots,
                  'response_bytes': len(response.content)}
        results.append(result)
        print(label, 'median_ms=', result['median_ms'], 'range_ms=', result['min_ms'], result['max_ms'], 'queries=', query_counts, flush=True)
    report = {'method': 'Django Client, serial in-process HTML requests, anonymous English session; SQLite; DEBUG=True; no web server, network, browser, static assets, concurrency or capacity measured.',
              'dataset': {'titles': 10000, 'copies': 30000, 'available_copies': 20000,
                          'publishers': 1, 'authors': 400, 'loans': 0,
                          'languages': len(languages), 'genres': len(genres),
                          'book_setup_seconds': round(seed_seconds, 3)},
              'warmup_per_case': 2, 'measured_requests_per_case': 5, 'results': results}
    if OUTPUT:
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print('Saved', OUTPUT, flush=True)
    connection.close()
    print('Complete: 10,000 synthetic titles and 30,000 copies; temporary database removed on exit.', flush=True)
