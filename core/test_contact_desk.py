from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse

from .models import ContactMessage


class ContactDeskTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("inbox-reader", is_staff=True)
        self.staff.user_permissions.add(Permission.objects.get(codename="view_contactmessage"))
        self.enquiry = ContactMessage.objects.create(
            first_name="Ani", last_name="Reader", email="ani+books@example.test",
            subject="Book Borrowing", message="Please extend my pickup window.",
        )
        self.url = reverse("inquiry", args=[self.enquiry.pk])
        self.client.force_login(self.staff)

    def grant_edit(self):
        self.staff.user_permissions.add(Permission.objects.get(codename="change_contactmessage"))

    def test_view_permission_does_not_allow_status_or_note_changes(self):
        page = self.client.get(self.url)
        self.assertContains(page, "Please extend my pickup window.")
        self.assertNotContains(page, 'name="staff_note"')
        response = self.client.post(self.url, {"status": "resolved", "staff_note": "Unauthorised"})
        self.assertEqual(response.status_code, 403)
        self.enquiry.refresh_from_db()
        self.assertEqual(self.enquiry.status, "open")
        self.assertEqual(self.enquiry.staff_note, "")

    def test_resolution_records_actor_and_reopening_clears_completion_time(self):
        self.grant_edit()
        self.assertRedirects(self.client.post(self.url, {"status": "resolved", "staff_note": "Confirmed by phone."}), self.url)
        self.enquiry.refresh_from_db()
        self.assertEqual(self.enquiry.status, "resolved")
        self.assertEqual(self.enquiry.handled_by_id, self.staff.pk)
        self.assertIsNotNone(self.enquiry.handled_at)
        self.assertRedirects(self.client.post(self.url, {"status": "in_progress", "staff_note": "Awaiting a new pickup date."}), self.url)
        self.enquiry.refresh_from_db()
        self.assertIsNone(self.enquiry.handled_at)
        self.assertEqual(self.enquiry.status, "in_progress")

    def test_invalid_status_is_rejected_and_message_text_is_escaped(self):
        self.grant_edit()
        self.enquiry.message = '<script>alert("message")</script>'
        self.enquiry.save(update_fields=["message"])
        page = self.client.post(self.url, {"status": "invented", "staff_note": "Do not save"})
        self.assertEqual(page.status_code, 200)
        self.assertFormError(page.context["form"], "status", "Select a valid choice. invented is not one of the available choices.")
        self.assertNotContains(page, '<script>alert("message")</script>')
        self.enquiry.refresh_from_db()
        self.assertEqual(self.enquiry.staff_note, "")

    def test_reply_url_and_filtered_inbox_use_saved_data(self):
        page = self.client.get(self.url)
        self.assertContains(page, "mailto:ani%2Bbooks@example.test")
        response = self.client.get(reverse("inbox"), {"q": "Ani", "status": "open"})
        self.assertEqual(list(response.context["page"].object_list), [self.enquiry])
        self.assertEqual(response.context["counts"]["open"], 1)
        self.staff.user_permissions.clear()
        self.assertEqual(self.client.get(reverse("inbox")).status_code, 403)
