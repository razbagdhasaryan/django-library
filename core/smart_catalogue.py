"""Bounded content search; only public book metadata enters the shared cache."""
from django.conf import settings
from django.core.cache import cache
from django.db import connection
from django.db.models import Count, Q
from django.db.models.expressions import RawSQL
from .catalogue import with_stock, personalize
from .models import Book, Loan, SavedBook
from .smart_rank import Document, content_index


def catalogue_documents():
    maximum = settings.SMART_CATALOGUE_LIMIT
    key = f'folio:smart-catalogue:v1:{maximum}'
    rows = cache.get(key)
    if rows is None:
        rows = list(Book.objects.order_by('-pk').values_list('pk', 'title', 'author', 'genre', 'description')[:maximum])
        # Limit large descriptions before sharing metadata or fitting the model.
        rows = [(pk, title, author, genre, description[:2400]) for pk, title, author, genre, description in rows]
        cache.set(key, rows, timeout=settings.SMART_CATALOGUE_TTL)
    return tuple(Document(*row) for row in rows)


def materialize(ranked):
    ids = [pk for pk, _score in ranked]
    books = with_stock().select_related("publisher").filter(pk__in=ids).in_bulk()
    return [books[pk] for pk in ids if pk in books]


def semantic_books(query, limit=24):
    return materialize(content_index(catalogue_documents()).search(query, limit=limit))


def fulltext_books(query, limit=24):
    query = ' '.join(query.split())[:300]
    if not query:
        return []
    if connection.vendor != 'postgresql':
        # Portable description search, preserving the existing Unicode folding.
        from .search import matching_words, rank_matches
        books = matching_words(with_stock().select_related("publisher"), query, ('title', 'author', 'description'))
        return list(rank_matches(books, query).order_by('search_relevance', 'pk')[:limit])
    from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVectorField
    # Same expression as migration 0016. No user input is interpolated into SQL.
    vector = RawSQL("to_tsvector('simple'::regconfig, coalesce(title, '') || ' ' || coalesce(author, '') || ' ' || coalesce(description, ''))", [], output_field=SearchVectorField())
    terms = SearchQuery(query, config='simple', search_type='plain')
    ranked = Book.objects.alias(fulltext_vector=vector).filter(fulltext_vector=terms)
    ranked = ranked.annotate(fulltext_rank=SearchRank(vector, terms)).order_by('-fulltext_rank', 'pk')
    return materialize(list(ranked.values_list('pk', 'fulltext_rank')[:limit]))


def recommended_books(member_id, limit=12):
    saved = list(SavedBook.objects.filter(member_id=member_id).values_list('book_id', flat=True)[:100])
    borrowed = list(Loan.objects.filter(member_id=member_id, picked_up_at__isnull=False)
                    .order_by('-picked_up_at').values_list('copy__book_id', flat=True)[:100])
    # Exclude all previously saved/borrowed titles, even beyond the profile sample.
    saved_all = SavedBook.objects.filter(member_id=member_id).values('book_id')
    borrowed_all = Loan.objects.filter(member_id=member_id, picked_up_at__isnull=False).values('copy__book_id')
    docs = catalogue_documents()
    liked = list(dict.fromkeys(saved + borrowed))
    excluded = set(Book.objects.filter(pk__in=[doc.id for doc in docs]).filter(Q(pk__in=saved_all) | Q(pk__in=borrowed_all)).values_list('pk', flat=True))
    ranked = content_index(docs).recommend(liked, excluded=excluded, limit=limit)
    books = materialize(ranked)
    if books:
        return books, 'personalized'
    fallback = Book.objects.select_related("publisher").exclude(pk__in=saved_all).exclude(pk__in=borrowed_all).annotate(
        stock=Count("copies", filter=Q(copies__status="available"), distinct=True),
        popularity=Count('copies__loans', filter=Q(copies__loans__picked_up_at__isnull=False), distinct=True)
    ).order_by('-popularity', '-stock', 'pk')[:limit]
    return list(fallback), 'popular'


def card_context(books, member_id):
    return personalize({'books': books}, member_id)
