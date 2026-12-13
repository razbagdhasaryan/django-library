from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from drf_spectacular.utils import extend_schema, OpenApiParameter, OpenApiResponse
from rest_framework import generics, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.throttling import ScopedRateThrottle

from core import catalogue, circulation, throttle
from core.forms import BorrowForm
from core.models import Book, Loan, SavedBook, WaitEntry
from core.search import matching_words, normalized_query, rank_matches, language_code, LANGUAGE_NAMES
from core.smart_catalogue import fulltext_books, semantic_books, recommended_books
from .serializers import BookSerializer, LoanSerializer, ReservationInput, SavedResult, RecommendationResult, QueueSerializer


class Catalogue(generics.ListAPIView):
    serializer_class = BookSerializer
    permission_classes = [AllowAny]

    @extend_schema(parameters=[OpenApiParameter('q', str), OpenApiParameter('genre', str),
                               OpenApiParameter('language', str), OpenApiParameter('available', bool)])
    def get(self, request, *args, **kwargs):
        return super().get(request, *args, **kwargs)

    def get_queryset(self):
        params = self.request.query_params
        books = catalogue.with_stock().select_related('publisher')
        q = normalized_query(params.get('q', ''))
        if genre := params.get('genre', '')[:50]:
            books = books.filter(genre=genre)
        if language := language_code(params.get('language', '')):
            books = books.filter(language=LANGUAGE_NAMES[language])
        if params.get('available', '').lower() in {'true', '1'}:
            books = books.filter(stock__gt=0)
        if q:
            return rank_matches(matching_words(books, q, ('title', 'author', 'isbn')), q).order_by('search_relevance', 'title', 'pk')
        return books.order_by('pk')


class BookDetail(generics.RetrieveAPIView):
    serializer_class = BookSerializer
    permission_classes = [AllowAny]
    queryset = catalogue.with_stock().select_related('publisher')


@method_decorator(never_cache, name='dispatch')
class MyLoans(generics.ListAPIView):
    serializer_class = LoanSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Loan.objects.none()
        return Loan.objects.filter(member=self.request.user).select_related('copy__book').prefetch_related('settlements').order_by('-pk')


@method_decorator(never_cache, name='dispatch')
class MyLoan(generics.RetrieveAPIView):
    serializer_class = LoanSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Loan.objects.none()
        return Loan.objects.filter(member=self.request.user).select_related('copy__book').prefetch_related('settlements')


@method_decorator(never_cache, name='dispatch')
class Reserve(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=ReservationInput, responses={201: LoanSerializer, 400: OpenApiResponse(description='Invalid reservation'), 409: OpenApiResponse(description='Circulation conflict'), 429: OpenApiResponse(description='Rate limit')})
    def post(self, request, pk):
        book = get_object_or_404(Book, pk=pk)
        serializer = ReservationInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        form = BorrowForm({'book_id': pk, **serializer.validated_data})
        if not form.is_valid():
            return Response({'errors': form.errors.get_json_data()}, status=400)
        slot = throttle.acquire('member-reserve', throttle.make_key(str(request.user.pk)),
                                settings.MEMBER_RESERVATION_RATE_LIMIT,
                                timedelta(minutes=settings.MEMBER_RESERVATION_RATE_WINDOW_MINUTES))
        if not slot.allowed:
            return Response({'detail': 'Reservation limit reached.'}, status=429, headers={'Retry-After': str(slot.wait)})
        succeeded = False
        try:
            Loan.objects.filter(copy__book=book).release_expired_holds()
            data = form.cleaned_data
            loan = circulation.reserve(book.pk, request.user.pk, data['first_name'], data['last_name'], data['phone'])
            succeeded = True
        except circulation.CirculationError as exc:
            return Response({'detail': str(exc)}, status=409)
        finally:
            if not succeeded:
                slot.release()
        return Response(LoanSerializer(loan).data, status=status.HTTP_201_CREATED)


@method_decorator(never_cache, name='dispatch')
class CancelHold(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={200: LoanSerializer, 409: OpenApiResponse(description='Not an open hold')})
    @transaction.atomic
    def post(self, request, pk):
        loan = get_object_or_404(Loan.objects.select_related('copy__book'), member=request.user, pk=pk)
        circulation.lock_title(loan.copy.book_id)
        loan = get_object_or_404(Loan.objects.select_for_update(of=('self',)).select_related('copy__book'), member=request.user, pk=pk)
        reason = 'expired' if loan.hold_expired() else 'cancelled'
        if not loan.release_hold(reason=reason, actor=request.user):
            return Response({'detail': 'Only a pending hold can be cancelled.'}, status=409)
        return Response(LoanSerializer(loan).data)


@method_decorator(never_cache, name='dispatch')
class MySaved(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = BookSerializer

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return Book.objects.none()
        ids = SavedBook.objects.filter(member=self.request.user).values('book_id')
        return catalogue.with_stock().select_related('publisher').filter(pk__in=ids).order_by('title', 'pk')


@method_decorator(never_cache, name='dispatch')
class SaveBook(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses=SavedResult)
    def put(self, request, pk):
        book = get_object_or_404(Book, pk=pk)
        SavedBook.objects.get_or_create(member=request.user, book=book)
        return Response({'saved': True})

    @extend_schema(request=None, responses=SavedResult)
    def delete(self, request, pk):
        SavedBook.objects.filter(member=request.user, book_id=pk).delete()
        return Response({'saved': False})


class SmartSearch(APIView):
    permission_classes = [AllowAny]
    # Expensive operations have a tighter shared (when Redis is configured) limit.
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'smart'

    @extend_schema(parameters=[OpenApiParameter('q', str, required=True), OpenApiParameter('mode', str, enum=['semantic', 'fulltext'])], responses=BookSerializer(many=True))
    def get(self, request):
        q = normalized_query(request.query_params.get('q', ''))
        mode = request.query_params.get('mode', 'semantic')
        if not q or mode not in {'semantic', 'fulltext'}:
            return Response({'detail': 'Provide q and a supported search mode.'}, status=400)
        books = fulltext_books(q) if mode == 'fulltext' else semantic_books(q)
        return Response(BookSerializer(books, many=True).data)


@method_decorator(never_cache, name='dispatch')
class MyRecommendations(APIView):
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'smart'

    @extend_schema(responses=RecommendationResult)
    def get(self, request):
        books, mode = recommended_books(request.user.pk)
        return Response({'mode': mode, 'books': BookSerializer(books, many=True).data})


@method_decorator(never_cache, name='dispatch')
class RenewLoan(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses={200: LoanSerializer, 409: OpenApiResponse(description='Loan cannot be renewed')})
    def post(self, request, pk):
        loan = get_object_or_404(Loan.objects.select_related('copy__book'), member=request.user, pk=pk)
        try:
            loan = circulation.renew(loan, actor=request.user)
        except circulation.CirculationError as exc:
            return Response({'detail': str(exc)}, status=409)
        return Response(LoanSerializer(loan).data)


@method_decorator(never_cache, name='dispatch')
class MyQueue(generics.ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = QueueSerializer

    def get_queryset(self):
        if not self.request.user.is_authenticated:
            return WaitEntry.objects.none()
        return WaitEntry.objects.filter(member=self.request.user).select_related('book').order_by('pk')


@method_decorator(never_cache, name='dispatch')
class QueueBook(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(request=ReservationInput, responses={200: QueueSerializer, 400: OpenApiResponse(description='Invalid details'), 409: OpenApiResponse(description='Circulation conflict'), 429: OpenApiResponse(description='Rate limit')})
    def post(self, request, pk):
        book = get_object_or_404(Book, pk=pk)
        serializer = ReservationInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        form = BorrowForm({'book_id': pk, **serializer.validated_data})
        if not form.is_valid():
            return Response({'errors': form.errors.get_json_data()}, status=400)
        slot = throttle.acquire('member-reserve', throttle.make_key(str(request.user.pk)),
                                settings.MEMBER_RESERVATION_RATE_LIMIT,
                                timedelta(minutes=settings.MEMBER_RESERVATION_RATE_WINDOW_MINUTES))
        if not slot.allowed:
            return Response({'detail': 'Reservation limit reached.'}, status=429, headers={'Retry-After': str(slot.wait)})
        succeeded = False
        try:
            Loan.objects.filter(copy__book=book).release_expired_holds()
            data = form.cleaned_data
            circulation.join_queue(pk, request.user.pk, data['first_name'], data['last_name'], data['phone'])
            succeeded = True
        except circulation.CirculationError as exc:
            return Response({'detail': str(exc)}, status=409)
        finally:
            if not succeeded:
                slot.release()
        # The scheduler may allocate a just-freed copy immediately; then the client can consult /me/loans/.
        entry = WaitEntry.objects.filter(member=request.user, book=book).select_related('book').first()
        if entry is None:
            return Response({'detail': 'Queue state changed. Check your loans and queue.'}, status=409)
        return Response(QueueSerializer(entry).data)

    @extend_schema(request=None, responses={204: None})
    def delete(self, request, pk):
        get_object_or_404(Book, pk=pk)
        circulation.leave_queue(pk, request.user.pk)
        return Response(status=204)
