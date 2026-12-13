"""The rate limiter reserves a slot first and checks afterwards (see core/throttle.py)."""
from datetime import timedelta

from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from . import throttle
from .models import ThrottleEvent

WINDOW = timedelta(minutes=10)


class ReserveFirstTests(TestCase):
    def test_exactly_limit_actions_fit_and_the_rest_are_refused_without_a_trace(self):
        results = [throttle.acquire("t", "k", 3, WINDOW) for _ in range(5)]
        self.assertEqual([r.allowed for r in results], [True, True, True, False, False])
        self.assertEqual(ThrottleEvent.objects.filter(scope="t", key="k").count(), 3)
        self.assertGreater(results[3].wait, 0)

    def test_a_request_that_finds_the_others_already_written_down_is_refused(self):
        # What parallel requests look like to the last one to commit: everybody else's row is already
        # there. This is why the limit cannot be overshot however many requests arrive at once.
        for _ in range(4):
            ThrottleEvent.objects.create(scope="t", key="k")
        self.assertFalse(throttle.acquire("t", "k", 4, WINDOW).allowed)
        self.assertEqual(ThrottleEvent.objects.filter(scope="t", key="k").count(), 4)

    def test_releasing_a_reservation_gives_the_slot_back(self):
        first = throttle.acquire("t", "k", 1, WINDOW)
        self.assertFalse(throttle.acquire("t", "k", 1, WINDOW).allowed)
        first.release()
        first.release()  # harmless twice
        self.assertTrue(throttle.acquire("t", "k", 1, WINDOW).allowed)

    def test_zero_disables_a_limit(self):
        self.assertTrue(all(throttle.acquire("t", "k", 0, WINDOW).allowed for _ in range(10)))
        self.assertEqual(ThrottleEvent.objects.count(), 0)

    def test_events_outside_the_window_do_not_count(self):
        throttle.acquire("t", "k", 1, WINDOW)
        ThrottleEvent.objects.update(created_at=timezone.now() - WINDOW - timedelta(seconds=1))
        self.assertTrue(throttle.acquire("t", "k", 1, WINDOW).allowed)

    def test_scopes_and_keys_are_independent(self):
        self.assertTrue(throttle.acquire("a", "k", 1, WINDOW).allowed)
        self.assertTrue(throttle.acquire("b", "k", 1, WINDOW).allowed)
        self.assertTrue(throttle.acquire("a", "other", 1, WINDOW).allowed)

    def test_blocked_for_only_reads(self):
        throttle.acquire("t", "k", 2, WINDOW)
        throttle.acquire("t", "k", 2, WINDOW)
        before = ThrottleEvent.objects.count()
        self.assertGreater(throttle.blocked_for("t", "k", 2, WINDOW), 0)
        self.assertEqual(throttle.blocked_for("t", "k", 3, WINDOW), 0)
        self.assertEqual(ThrottleEvent.objects.count(), before)

    def test_prune_removes_only_events_that_can_no_longer_count(self):
        ThrottleEvent.objects.create(scope="t", key="old")
        ThrottleEvent.objects.create(scope="t", key="new")
        ThrottleEvent.objects.filter(key="old").update(created_at=timezone.now() - throttle.retention() - timedelta(minutes=1))
        self.assertEqual(throttle.prune(), 1)
        self.assertEqual(list(ThrottleEvent.objects.values_list("key", flat=True)), ["new"])


class LoginAttemptTests(TestCase):
    def request(self, ip="10.1.1.1"):
        return RequestFactory().post("/login/", REMOTE_ADDR=ip)

    def test_attempts_are_reserved_up_front_and_success_gives_the_address_slot_back(self):
        request = self.request()
        attempt = throttle.begin_login_attempt(request, "Reader@Example.com")
        self.assertTrue(attempt.allowed)
        self.assertEqual(ThrottleEvent.objects.count(), 2)  # counted as a failure until proven otherwise
        attempt.succeeded()
        self.assertEqual(ThrottleEvent.objects.count(), 0)

    @override_settings(LOGIN_MAX_FAILURES=3)
    def test_a_refused_attempt_leaves_no_rows_and_reports_the_wait(self):
        request = self.request()
        for _ in range(3):
            self.assertTrue(throttle.begin_login_attempt(request, "a@example.com").allowed)
        rows = ThrottleEvent.objects.count()
        refused = throttle.begin_login_attempt(request, "a@example.com")
        self.assertFalse(refused.allowed)
        self.assertGreater(refused.wait, 0)
        self.assertEqual(ThrottleEvent.objects.count(), rows)
        self.assertGreater(throttle.login_lockout_seconds(request, "A@example.com "), 0)
        self.assertEqual(throttle.login_lockout_seconds(request, "b@example.com"), 0)

    @override_settings(LOGIN_MAX_FAILURES_PER_IP=2, LOGIN_MAX_FAILURES=100)
    def test_a_refused_ip_scope_also_gives_back_the_user_slot(self):
        request = self.request()
        throttle.begin_login_attempt(request, "a@example.com")
        throttle.begin_login_attempt(request, "b@example.com")
        self.assertFalse(throttle.begin_login_attempt(request, "c@example.com").allowed)
        self.assertEqual(ThrottleEvent.objects.filter(scope=throttle.LOGIN_USER_SCOPE).count(), 2)
