from django.urls import path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView, SpectacularRedocView
from . import views

urlpatterns = [
    path('books/', views.Catalogue.as_view(), name='api-books'),
    path('books/<int:pk>/', views.BookDetail.as_view(), name='api-book'),
    path('books/<int:pk>/reserve/', views.Reserve.as_view(), name='api-reserve'),
    path('books/<int:pk>/saved/', views.SaveBook.as_view(), name='api-save'),
    path('search/', views.SmartSearch.as_view(), name='api-smart-search'),
    path('me/loans/', views.MyLoans.as_view(), name='api-loans'),
    path('me/loans/<int:pk>/', views.MyLoan.as_view(), name='api-loan'),
    path('me/loans/<int:pk>/renew/', views.RenewLoan.as_view(), name='api-renew-loan'),
    path('me/queue/', views.MyQueue.as_view(), name='api-queue'),
    path('books/<int:pk>/queue/', views.QueueBook.as_view(), name='api-book-queue'),
    path('me/loans/<int:pk>/cancel/', views.CancelHold.as_view(), name='api-cancel-hold'),
    path('me/saved/', views.MySaved.as_view(), name='api-saved'),
    path('me/recommendations/', views.MyRecommendations.as_view(), name='api-recommendations'),
    path('schema/', SpectacularAPIView.as_view(), name='api-schema'),
    path('docs/', SpectacularSwaggerView.as_view(url_name='api-schema'), name='api-docs'),
    path('redoc/', SpectacularRedocView.as_view(url_name='api-schema'), name='api-redoc'),
]
