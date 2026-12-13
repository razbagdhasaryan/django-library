from rest_framework import serializers
from core.models import Book, Loan, WaitEntry


class BookSerializer(serializers.ModelSerializer):
    publisher = serializers.CharField(source='publisher.name', read_only=True)
    available_copies = serializers.IntegerField(source='stock', read_only=True)
    cover_url = serializers.CharField(read_only=True)

    class Meta:
        model = Book
        fields = ('id', 'title', 'author', 'publisher', 'description', 'genre', 'language', 'isbn',
                  'edition', 'publication_year', 'page_count', 'available_copies', 'cover_url')
        read_only_fields = fields


class LoanSerializer(serializers.ModelSerializer):
    book_id = serializers.IntegerField(source='copy.book_id', read_only=True)
    title = serializers.CharField(source='copy.book.title', read_only=True)
    state = serializers.CharField(read_only=True)
    outstanding = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = Loan
        fields = ('id', 'book_id', 'title', 'state', 'loan_date', 'due_date', 'return_date',
                  'hold_expires_at', 'picked_up_at', 'outstanding')
        read_only_fields = fields


class ReservationInput(serializers.Serializer):
    first_name = serializers.CharField(max_length=150)
    last_name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=40)


class SavedResult(serializers.Serializer):
    saved = serializers.BooleanField()


class RecommendationResult(serializers.Serializer):
    mode = serializers.ChoiceField(choices=['personalized', 'popular'])
    books = BookSerializer(many=True)


class QueueSerializer(serializers.ModelSerializer):
    title = serializers.CharField(source='book.title', read_only=True)
    book_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = WaitEntry
        fields = ('id', 'book_id', 'title', 'joined_at', 'paused')
        read_only_fields = fields
