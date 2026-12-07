from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from web.models import YouTubeVideo


class SuperDashboardTutorialTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.superuser = user_model.objects.create_superuser(
            username="tutorial-superuser", password="safe-password"
        )
        self.user = user_model.objects.create_user(
            username="tutorial-ordinary-user", password="safe-password"
        )
        self.client = Client()
        self.list_url = reverse("web:super_exam_tutorials")

    def test_tutorial_routes_require_an_active_superuser(self):
        self.assertEqual(self.client.get(self.list_url).status_code, 302)

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.list_url).status_code, 403)

        inactive_superuser = get_user_model().objects.create_superuser(
            username="inactive-tutorial-superuser", password="safe-password"
        )
        inactive_superuser.is_active = False
        inactive_superuser.save(update_fields=["is_active"])
        self.client.force_login(inactive_superuser)
        self.assertIn(self.client.get(self.list_url).status_code, (302, 403))

        self.client.force_login(self.superuser)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Exam Tutorials")
        self.assertContains(response, "Add Tutorial")
        self.assertContains(response, "Exam Tutorials")

    def test_invalid_youtube_url_is_rejected_inline(self):
        self.client.force_login(self.superuser)

        response = self.client.post(
            reverse("web:super_exam_tutorial_add"),
            {
                "description": "Invalid link",
                "url": "https://example.com/video",
                "display_order": "1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Enter a valid YouTube watch, share, or embed link.",
        )
        self.assertFalse(YouTubeVideo.objects.filter(description="Invalid link").exists())

    def test_new_tutorials_default_to_draft_and_publishing_controls_homepage(self):
        self.client.force_login(self.superuser)
        add_url = reverse("web:super_exam_tutorial_add")
        response = self.client.post(
            add_url,
            {
                "description": "പരീക്ഷാ തയ്യാറെടുപ്പ്",
                "url": "https://youtu.be/dQw4w9WgXcQ",
                "display_order": "2",
            },
        )
        self.assertEqual(response.status_code, 302)
        tutorial = YouTubeVideo.objects.get(description="പരീക്ഷാ തയ്യാറെടുപ്പ്")
        self.assertFalse(tutorial.is_published)
        self.assertNotContains(self.client.get(reverse("web:index")), tutorial.description)

        toggle_url = reverse(
            "web:super_exam_tutorial_toggle", kwargs={"pk": tutorial.pk}
        )
        self.assertEqual(self.client.post(toggle_url).status_code, 302)
        tutorial.refresh_from_db()
        self.assertTrue(tutorial.is_published)
        homepage = self.client.get(reverse("web:index"))
        self.assertContains(homepage, tutorial.description)
        self.assertContains(homepage, tutorial.watch_url())
        self.assertContains(homepage, tutorial.thumbnail_url())

        self.assertEqual(self.client.post(toggle_url).status_code, 302)
        tutorial.refresh_from_db()
        self.assertFalse(tutorial.is_published)
        self.assertNotContains(self.client.get(reverse("web:index")), tutorial.description)

    def test_published_homepage_tutorials_use_display_order_then_primary_key(self):
        first = YouTubeVideo.objects.create(
            description="Second in display order",
            url="https://www.youtube.com/watch?v=M7lc1UVf-VE",
            display_order=20,
            is_published=True,
        )
        second = YouTubeVideo.objects.create(
            description="First in display order",
            url="https://www.youtube.com/embed/aqz-KE-bpKQ",
            display_order=10,
            is_published=True,
        )
        draft = YouTubeVideo.objects.create(
            description="Hidden draft",
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            display_order=1,
            is_published=False,
        )

        response = self.client.get(reverse("web:index"))
        body = response.content.decode()
        self.assertLess(body.index(second.description), body.index(first.description))
        self.assertNotContains(response, draft.description)

        first.display_order = 0
        first.save(update_fields=["display_order"])
        reordered = self.client.get(reverse("web:index")).content.decode()
        self.assertLess(reordered.index(first.description), reordered.index(second.description))

    def test_post_actions_require_csrf_tokens(self):
        tutorial = YouTubeVideo.objects.create(
            description="CSRF tutorial",
            url="https://youtu.be/dQw4w9WgXcQ",
        )
        toggle_url = reverse(
            "web:super_exam_tutorial_toggle", kwargs={"pk": tutorial.pk}
        )
        delete_url = reverse(
            "web:super_exam_tutorial_delete", kwargs={"pk": tutorial.pk}
        )
        csrf_toggle_client = Client(enforce_csrf_checks=True)
        csrf_toggle_client.force_login(self.superuser)
        csrf_delete_client = Client(enforce_csrf_checks=True)
        csrf_delete_client.force_login(self.superuser)
        toggle_response = csrf_toggle_client.post(toggle_url)
        delete_response = csrf_delete_client.post(delete_url)
        self.assertIn(toggle_response.status_code, (302, 403))
        self.assertIn(delete_response.status_code, (302, 403))
        self.assertTrue(YouTubeVideo.objects.filter(pk=tutorial.pk).exists())

    def test_youtube_id_extraction_supports_watch_share_and_embed_links(self):
        cases = (
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10s", "dQw4w9WgXcQ"),
            ("https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        )
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(YouTubeVideo.extract_video_id(url), expected)
        self.assertIsNone(YouTubeVideo.extract_video_id("https://example.com/video"))
