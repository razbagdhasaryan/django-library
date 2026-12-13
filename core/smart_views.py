from datetime import timedelta
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.http import HttpResponse
from . import throttle
from .smart_catalogue import semantic_books, fulltext_books, recommended_books, card_context
from .search import normalized_query


def limit(request):
    identity = str(request.user.pk) if request.user.is_authenticated else throttle.client_ip(request)
    slot = throttle.acquire('smart-search', throttle.make_key(identity), 30, timedelta(minutes=1))
    if not slot.allowed:
        return HttpResponse('Too many requests. Please try again shortly.', status=429, headers={'Retry-After': str(slot.wait)})
    return None


@require_GET
@never_cache
def search(request):
    q = normalized_query(request.GET.get('q', ''))
    mode = request.GET.get('mode', 'semantic')
    mode = mode if mode in {'semantic', 'fulltext'} else 'semantic'
    if q:
        response = limit(request)
        if response is not None:
            return response
    books = (fulltext_books(q) if mode == 'fulltext' else semantic_books(q)) if q else []
    return render(request, 'core/smart_search.html', {'q': q, 'mode': mode, **card_context(books, request.user.pk)})


@login_required
@require_GET
@never_cache
def recommendations(request):
    response = limit(request)
    if response is not None:
        return response
    books, mode = recommended_books(request.user.pk)
    return render(request, 'core/smart_recommendations.html', {'mode': mode, **card_context(books, request.user.pk)})
