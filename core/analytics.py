from datetime import datetime, time, timedelta
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from .models import Book, BookCopy, Loan


def snapshot(days=30):
    today = timezone.localdate()
    start = today - timedelta(days=days - 1)
    start_at = timezone.make_aware(datetime.combine(start, time.min))
    end_at = timezone.make_aware(datetime.combine(today + timedelta(days=1), time.min))
    checkouts = Loan.objects.filter(picked_up_at__gte=start_at, picked_up_at__lt=end_at)
    daily = dict(checkouts.annotate(day=TruncDate('picked_up_at')).values('day').annotate(n=Count('pk')).values_list('day', 'n'))
    trend = [{'day': start + timedelta(days=i), 'count': daily.get(start + timedelta(days=i), 0)} for i in range(days)]
    peak = max([row['count'] for row in trend] + [1])
    for row in trend:
        row['percent'] = round(100 * row['count'] / peak)
    top = list(checkouts.values('copy__book_id', 'copy__book__title').annotate(n=Count('pk')).order_by('-n', 'copy__book_id')[:10])
    statuses = dict(BookCopy.objects.values('status').annotate(n=Count('pk')).values_list('status', 'n'))
    kpis = Loan.objects.aggregate(
        active=Count('pk', filter=Q(picked_up_at__isnull=False, return_date__isnull=True)),
        holds=Count('pk', filter=Q(picked_up_at__isnull=True, return_date__isnull=True, hold_expires_at__gt=timezone.now())),
        overdue=Count('pk', filter=Q(picked_up_at__isnull=False, return_date__isnull=True, due_date__lt=today)),
    )
    kpis.update(titles=Book.objects.count(), copies=sum(statuses.values()), available=statuses.get('available', 0), checkouts=sum(daily.values()))
    return {'days': days, 'kpis': kpis, 'trend': trend, 'top': top, 'peak': max([row['count'] for row in trend] + [0]), 'end_date': today,
            'inventory': [(label, statuses.get(key, 0)) for key, label in BookCopy.STATUS_CHOICES]}


@staff_member_required
@permission_required(('core.view_loan', 'core.view_bookcopy'), raise_exception=True)
@require_GET
@never_cache
def dashboard(request):
    days = {'7': 7, '30': 30, '90': 90}.get(request.GET.get('days'), 30)
    return render(request, 'core/analytics.html', snapshot(days))
