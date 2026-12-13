import logging

from django.contrib.auth import authenticate, login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.forms import PasswordResetForm
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _

from . import throttle
from .forms import RegistrationForm

logger = logging.getLogger(__name__)


def login_view(request):
    if request.user.is_authenticated:
        return redirect("home")
    error = False
    locked_for = 0
    if request.method == "POST":
        username = (request.POST.get("username") or "").strip()
        if "@" in username:
            username = username.lower()
        password = request.POST.get("password") or ""
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            if not request.POST.get("remember"):
                request.session.set_expiry(
                    0
                )  # "Remember me" off: the sign-in ends with the browser session
            next_url = request.POST.get("next", "")
            if next_url and url_has_allowed_host_and_scheme(
                next_url, {request.get_host()}, require_https=request.is_secure()
            ):
                return redirect(next_url)
            return redirect("home")
        locked_for = throttle.login_lockout_seconds(
            request, username
        )  # read-only; this failure may have tripped it
        error = not locked_for
    response = render(
        request,
        "core/login.html",
        {
            "login_error": error,
            "login_locked": bool(locked_for),
            "lockout_wait": throttle.human_wait(locked_for) if locked_for else "",
            "next": request.POST.get("next") or request.GET.get("next", ""),
        },
        status=429 if locked_for else 200,
    )
    if locked_for:
        response["Retry-After"] = str(locked_for)
    return response


def register_view(request):
    if request.user.is_authenticated:
        return redirect("home")
    is_post = request.method == "POST"
    form = RegistrationForm(request.POST) if is_post else RegistrationForm()
    errors = []
    wait = 0
    if is_post:
        slot = throttle.reserve_register(request)
        if not slot.allowed:
            wait = slot.wait
            errors = [_("Too many sign-ups from your network. Please try again later.")]
        elif form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save()
            except IntegrityError:  # two sign-ups with the same e-mail raced past the form's check
                slot.release()
                errors = [_("An account with this email already exists.")]
            else:
                login(request, user)
                next_url = request.POST.get("next", "")
                if next_url and url_has_allowed_host_and_scheme(
                    next_url, {request.get_host()}, require_https=request.is_secure()
                ):
                    return redirect(next_url)
                return redirect("home")
        else:
            slot.release()
            errors = form.error_list()
    response = render(
        request,
        "core/register.html",
        {
            "form": form,
            "registration_errors": errors,
            "next": request.POST.get("next") or request.GET.get("next", ""),
        },
        status=429 if wait else 200,
    )
    if wait:
        response["Retry-After"] = str(wait)
    return response


def logout_view(request):
    if request.method == "POST":
        logout(request)
    return redirect("home")


class SafePasswordResetForm(PasswordResetForm):
    """Django's reset form, hardened: one mailbox can only be mailed a few times per window (so the form
    cannot be used to flood someone's inbox), and a mail-server problem never turns into an error page
    that would also reveal whether an address has an account."""

    def get_users(self, email):
        if not throttle.reserve_password_reset_email(email).allowed:
            return iter(())
        return super().get_users(email)

    def send_mail(self, *args, **kwargs):
        try:
            super().send_mail(*args, **kwargs)
        except Exception:  # SMTP down, wrong credentials, ...
            logger.exception("Could not send the password-reset e-mail")


class ThrottledPasswordResetView(auth_views.PasswordResetView):
    """'Forgot your password?' - the answer is always the same page, whether or not the address is registered."""

    form_class = SafePasswordResetForm
    template_name = "core/password_reset_form.html"
    email_template_name = "core/email/password_reset_email.txt"
    subject_template_name = "core/email/password_reset_subject.txt"
    success_url = reverse_lazy("password_reset_done")

    def post(self, request, *args, **kwargs):
        self._slot = throttle.reserve_password_reset(request)
        if not self._slot.allowed:
            context = self.get_context_data(
                form=self.get_form(), throttled_wait=throttle.human_wait(self._slot.wait)
            )
            response = self.render_to_response(context)
            response.status_code = 429
            response["Retry-After"] = str(self._slot.wait)
            return response
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        self._slot.release()  # a mistyped address is not a request
        return super().form_invalid(form)
