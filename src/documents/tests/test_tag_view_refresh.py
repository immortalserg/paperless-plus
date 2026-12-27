from pathlib import Path
from unittest import mock

import pytest
from django.conf import settings
from django.core.cache import cache
from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import Document
from documents.models import StoragePath
from documents.models import Tag
from documents.signals.tag_view import PENDING_KEY
from documents.tasks import refresh_tag_view
from paperless.settings.custom import parse_beat_schedule
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory


class TestTagViewRefresh(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        cache.delete(PENDING_KEY)
        self.addCleanup(cache.delete, PENDING_KEY)
        self.enterContext(
            mock.patch.dict("os.environ", {"PAPERLESS_PLUS_TAG_VIEW": "linux"}),
        )
        self.client.force_authenticate(user=UserFactory(superuser=True))
        self.originals = Path(settings.ORIGINALS_DIR)
        self.view = self.originals.parent / "tags"
        self.banks = Tag.objects.create(name="Banks")
        self.revolut = Tag.objects.create(name="Revolut", tn_parent=self.banks)
        self.document = self.add_document("Invoice")

    def add_document(self, title):
        document = DocumentFactory(
            title=title,
            correspondent=None,
            filename=f"{title}.pdf",
            mime_type="application/pdf",
        )
        (self.originals / f"{title}.pdf").write_bytes(title.encode())
        return document

    def links(self):
        refresh_tag_view()
        return {
            str(path.relative_to(self.view).parent): path.read_bytes().decode()
            for path in self.view.rglob("*.pdf")
        }

    def requests(self, change):
        """Run a change and return how many refreshes it queued."""
        cache.delete(PENDING_KEY)
        with (
            mock.patch("documents.tasks.refresh_tag_view.apply_async") as queue,
            self.captureOnCommitCallbacks(execute=True),
        ):
            change()
        return queue.call_count

    def test_changes_queue_one_refresh(self):
        def bulk():
            for tag in (self.banks, self.revolut):
                self.document.tags.add(tag)
            self.document.title = "Changed"
            self.document.save()

        self.assertEqual(self.requests(bulk), 1)
        for change in (
            lambda: self.document.tags.remove(self.banks),
            self.document.delete,
            lambda: self.document.restore(strict=False),
            self.revolut.delete,
        ):
            with self.subTest(change=change):
                self.assertEqual(self.requests(change), 1)

    def test_disabled_queues_nothing(self):
        with mock.patch.dict("os.environ", {"PAPERLESS_PLUS_TAG_VIEW": "disabled"}):
            self.assertEqual(self.requests(self.banks.save), 0)
            refresh_tag_view()
        self.assertFalse(self.view.exists())

    def test_unreachable_broker_does_not_break_the_change(self):
        with (
            mock.patch(
                "documents.tasks.refresh_tag_view.apply_async",
                side_effect=OSError("no broker"),
            ),
            self.captureOnCommitCallbacks(execute=True),
        ):
            response = self.client.patch(
                f"/api/tags/{self.banks.pk}/",
                {"color": "#ffffff"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(cache.get(PENDING_KEY))

    def test_view_follows_documents_and_tags(self):
        self.document.tags.add(self.banks, self.revolut)
        self.assertEqual(self.links(), {"Banks/Revolut": "Invoice"})

        self.revolut.name = "REVOLUT"
        self.revolut.save()
        self.assertEqual(self.links(), {"Banks/REVOLUT": "Invoice"})

        (self.originals / "Medical").mkdir()
        (self.originals / "Invoice.pdf").rename(self.originals / "Medical" / "a.pdf")
        Document.objects.filter(pk=self.document.pk).update(filename="Medical/a.pdf")
        self.assertEqual(self.links(), {"Banks/REVOLUT": "Invoice"})

        self.document.delete()
        self.assertEqual(self.links(), {})
        self.document.restore(strict=False)
        self.assertEqual(self.links(), {"Banks/REVOLUT": "Invoice"})

        self.document.tags.remove(self.revolut)
        self.revolut.delete()
        self.assertEqual(self.links(), {"Banks": "Invoice"})
        self.assertFalse((self.view / "Banks" / "REVOLUT").exists())

    def test_missing_original_does_not_stop_the_view(self):
        broken = self.add_document("Broken")
        (self.originals / "Broken.pdf").unlink()
        for document in (self.document, broken):
            document.tags.add(self.banks)
        with self.assertLogs("paperless.tasks", level="WARNING") as logs:
            self.assertEqual(self.links(), {"Banks": "Invoice"})
        self.assertIn(str(broken.pk), logs.output[0])

    def test_conflict_and_invalid_mode_are_logged(self):
        self.document.tags.add(self.banks)
        self.links()
        link = next(self.view.rglob("*.pdf"))
        link.unlink()
        link.write_bytes(b"foreign")
        with self.assertLogs("paperless.tasks", level="ERROR"):
            refresh_tag_view()
        self.assertEqual(link.read_bytes(), b"foreign")
        with (
            mock.patch.dict("os.environ", {"PAPERLESS_PLUS_TAG_VIEW": "yes"}),
            self.assertLogs("paperless.tasks", level="ERROR") as logs,
        ):
            refresh_tag_view()
        self.assertIn("must be one of", logs.output[0])

    def test_moving_files_queues_a_refresh(self):
        self.document.storage_path = StoragePath.objects.create(
            name="Medical",
            path="Medical/{{ title }}",
        )
        self.assertEqual(self.requests(self.document.save), 1)
        self.document.refresh_from_db()
        self.assertEqual(self.document.filename, "Medical/Invoice.pdf")
        self.document.tags.add(self.banks)
        self.assertEqual(self.links(), {"Banks": "Invoice"})


@pytest.mark.parametrize("mode", ["disabled", "linux"])
def test_schedule_only_when_enabled(mode, monkeypatch):
    monkeypatch.setenv("PAPERLESS_SECRET_KEY", "test-secret")
    monkeypatch.setenv("PAPERLESS_PLUS_TAG_VIEW", mode)
    assert ("Refresh filesystem tag view" in parse_beat_schedule()) == (mode == "linux")
