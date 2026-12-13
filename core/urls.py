from django.contrib.auth import views as auth_views
from django.urls import path, reverse_lazy

from . import auth_views as accounts
from . import catalogue_admin, contact_desk, desk, health, ops_views, reader_views, reminders, shelf, staff_views, views
from . import discovery_actions, discovery_views, analytics, smart_views

urlpatterns = [
    path("desk/analytics/", analytics.dashboard, name="staff_analytics"),
    path("discover/smart/", smart_views.search, name="smart_search"),
    path("account/recommendations/", smart_views.recommendations, name="smart_recommendations"),
    path("health/live/", health.live, name="health_live"),
    path("health/ready/", health.ready, name="health_ready"),
    path("desk/", desk.desk, name="desk"),
    path("desk/messages/", contact_desk.inbox, name="inbox"),
    path("desk/requests/", discovery_actions.acquisition_requests, name="acquisition_requests"),
    path("desk/requests/<int:pk>/", discovery_actions.acquisition_update, name="acquisition_update"),
    path("desk/messages/<int:pk>/", contact_desk.inquiry, name="inquiry"),
    path("desk/readers/", staff_views.readers, name="readers"),
    path("desk/readers/<int:pk>/", staff_views.reader_detail, name="reader_detail"),
    path("desk/readers/<int:pk>/update/", staff_views.reader_update, name="reader_update"),
    path("desk/checkout/", staff_views.walkin_checkout, name="walkin_checkout"),
    path("desk/loans/<int:pk>/settle/", staff_views.settle_loan, name="settle_loan"),
    path("desk/copies/<int:pk>/incident/", staff_views.copy_incident, name="copy_incident"),
    path("desk/catalogue/", catalogue_admin.manage_catalogue, name="manage_catalogue"),
    path("desk/catalogue/export/", catalogue_admin.export_catalogue, name="export_catalogue"),
    path("desk/catalogue/template/", catalogue_admin.catalogue_csv_template, name="catalogue_csv_template"),
    path("desk/operations/", ops_views.operations, name="operations"),
    path("desk/operations/<int:pk>/retry/", ops_views.retry_delivery, name="retry_delivery"),
    path("desk/inventory/", desk.inventory, name="inventory"),
    path("desk/activity/", desk.activity, name="activity"),
    path("desk/loans/<int:pk>/handover/", desk.handover, name="handover"),
    path("", views.home, name="home"),
    path("explore/", views.explore, name="explore"),
    path("discover/books/<str:work_id>/", discovery_views.discovery_book, name="discovery_book"),
    path("discover/books/<str:work_id>/save/", discovery_actions.external_save, name="external_save"),
    path("discover/books/<str:work_id>/request/", discovery_actions.request_title, name="request_title"),
    path("book/<int:pk>/", reader_views.book_detail, name="book_detail"),
    path("about/", views.about, name="about"),
    path("contact/", views.contact, name="contact"),
    path("login/", accounts.login_view, name="login"),
    path("register/", accounts.register_view, name="register"),
    path("logout/", accounts.logout_view, name="logout"),
    path("password-reset/", accounts.ThrottledPasswordResetView.as_view(), name="password_reset"),
    path(
        "password-reset/sent/",
        auth_views.PasswordResetDoneView.as_view(template_name="core/password_reset_done.html"),
        name="password_reset_done",
    ),
    path(
        "password-reset/complete/",
        auth_views.PasswordResetCompleteView.as_view(template_name="core/password_reset_complete.html"),
        name="password_reset_complete",
    ),
    path(
        "password-reset/<uidb64>/<token>/",
        auth_views.PasswordResetConfirmView.as_view(
            template_name="core/password_reset_confirm.html",
            success_url=reverse_lazy("password_reset_complete"),
        ),
        name="password_reset_confirm",
    ),
    path("account/reminders/", reminders.settings_view, name="reminder_settings"),
    path("account/reminders/confirm/<str:token>/", reminders.verify, name="verify_reminders"),
    path("account/", shelf.account, name="account"),
    path("book/<int:pk>/reserve/", reader_views.reserve_book, name="reserve_book"),
    path("book/<int:pk>/saved/", reader_views.save_book, name="save_book"),
    path("book/<int:pk>/queue/leave/", reader_views.leave_queue, name="leave_queue"),
    path("borrow/slip/<uuid:token>/<str:action>/change/", reader_views.loan_action, name="loan_action"),
    path("services/", views.services, name="services"),
    path("process-borrow/", reader_views.process_borrow, name="process_borrow"),
    path("borrow/slip/<uuid:token>/", reader_views.borrow_slip, name="borrow_slip"),
    path(
        "borrow/slip/<uuid:token>/barcode.png", reader_views.borrow_barcode_png, name="borrow_barcode_png"
    ),
    path("borrow/slip/<uuid:token>/download.pdf", reader_views.borrow_slip_pdf, name="borrow_slip_pdf"),
]
