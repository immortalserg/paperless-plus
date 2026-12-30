from datetime import date
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import Permission
from django.db import IntegrityError
from django.db import transaction
from django.utils import timezone
from guardian.shortcuts import get_users_with_perms
from rest_framework import status
from rest_framework.test import APITestCase

from documents import bulk_edit
from documents.models import Correspondent
from documents.models import Document
from documents.models import PaperlessTask
from documents.models import StoragePath
from documents.models import Tag
from documents.permissions import set_permissions_for_objects
from documents.sanity_checker import check_sanity
from documents.search import get_backend
from documents.tasks import bulk_update_documents
from documents.tasks import empty_trash
from documents.tasks import translate_document
from documents.utils import compute_checksum
from paperless_plus.tests.test_translation import RUSSIAN
from paperless_plus.tests.test_translation import Provider
from paperless_plus.tests.test_translation import create
from paperless_plus.tests.test_translation import text_of
from paperless_plus.translation import TranslationError
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory

ENVIRONMENT = {
    "PAPERLESS_PLUS_TRANSLATE_URL": "http://translate:5000",
    "PAPERLESS_PLUS_TRANSLATE_LANGUAGES": "ru, en,ru,../x",
    "PAPERLESS_PLUS_HIERARCHICAL_STORAGE": "true",
}


class TestTranslations(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict("os.environ", ENVIRONMENT))
        self.provider = Provider()
        self.enterContext(
            mock.patch(
                "paperless_plus.translation.documents.get_provider",
                lambda: self.provider,
            ),
        )
        self.user = UserFactory(superuser=True)
        self.client.force_authenticate(user=self.user)
        self.folder = StoragePath.objects.create(name="Finance", path="{{ title }}")
        self.tag = Tag.objects.create(name="Bills")
        source = create(Path(settings.ORIGINALS_DIR) / "source.pdf")
        self.original = DocumentFactory(
            title="Facture",
            correspondent=Correspondent.objects.create(name="Clinique"),
            storage_path=self.folder,
            owner=self.user,
            created=date(2026, 3, 12),
            filename="source.pdf",
            mime_type="application/pdf",
            checksum=compute_checksum(source),
        )
        self.original.tags.add(self.tag)
        self.original.refresh_from_db()

    @property
    def url(self):
        return f"/api/documents/{self.original.pk}/translations/"

    def translate(self, language="ru"):
        with self.captureOnCommitCallbacks(execute=True):
            result = translate_document(self.original.pk, language, self.user.pk)
        return Document.objects.get(pk=result["document_id"])

    def found(self):
        return get_backend().search_ids("Клиника", user=None)

    def files(self):
        root = Path(settings.ORIGINALS_DIR)
        return sorted(
            str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()
        )

    def save(self, document, **values):
        for name, value in values.items():
            setattr(document, name, value)
        with self.captureOnCommitCallbacks(execute=True):
            document.save()

    def test_creates_a_linked_document(self):
        before = self.original.source_path.read_bytes()
        translation = self.translate()

        self.assertEqual(
            self.files(),
            ["Finance/Facture.pdf", "Finance/Facture_ru.pdf"],
        )
        self.assertEqual(self.original.source_path.read_bytes(), before)
        self.assertEqual(translation.translation_of, self.original)
        self.assertEqual(translation.title, "Facture_ru")
        self.assertEqual(translation.owner, self.user)
        self.assertEqual(translation.storage_path, self.folder)
        self.assertEqual(translation.correspondent, self.original.correspondent)
        self.assertEqual(translation.created, self.original.created)
        self.assertEqual(list(translation.tags.all()), [self.tag])
        self.assertIn("Итого к оплате", translation.content)
        self.assertEqual(translation.page_count, 1)
        self.assertTrue(translation.thumbnail_path.is_file())
        self.assertEqual(
            translation.checksum,
            compute_checksum(translation.source_path),
        )
        self.assertIn("Клиника", text_of(translation.source_path))
        self.assertEqual(
            [entry["message"] for entry in check_sanity()[translation.pk]],
            [],
        )
        self.assertIn(translation.pk, self.found())

    def test_creates_no_workflow_run_and_no_loop(self):
        with mock.patch("documents.signals.handlers.run_workflows") as run:
            translation = self.translate()
        run.assert_not_called()
        with self.assertRaisesRegex(TranslationError, "Only original"):
            translate_document(translation.pk, "en")

    def test_metadata_follows_the_original(self):
        translation = self.translate()
        other = StoragePath.objects.create(name="Archive", path="{{ title }}")
        owner = UserFactory()
        self.save(self.original, title="Rechnung", storage_path=other, owner=owner)
        self.original.tags.clear()
        translation.refresh_from_db()
        self.assertEqual(translation.title, "Rechnung_ru")
        self.assertEqual(translation.owner, owner)
        self.assertEqual(translation.tags.count(), 0)
        self.assertEqual(
            self.files(),
            ["Archive/Rechnung.pdf", "Archive/Rechnung_ru.pdf"],
        )

        # Also if only the side of the tag is changed
        self.tag.documents.add(self.original)
        self.assertEqual(list(translation.tags.all()), [self.tag])

        # The translation cannot be separated from its original
        self.save(translation, title="Something", storage_path=None)
        translation.refresh_from_db()
        self.assertEqual(translation.title, "Rechnung_ru")
        self.assertEqual(translation.storage_path, other)
        self.assertEqual(translation.filename, "Archive/Rechnung_ru.pdf")

    def test_permissions_follow_the_original(self):
        reader, late = UserFactory(), UserFactory()

        def grant(*users):
            set_permissions_for_objects(
                {"view": {"users": [user.pk for user in users], "groups": []}},
                Document,
                [self.original.pk],
            )

        grant(reader)
        translation = self.translate()
        self.assertEqual(list(get_users_with_perms(translation)), [reader])
        grant(late)
        self.assertEqual(list(get_users_with_perms(translation)), [late])

    def test_translating_again_replaces_the_file(self):
        translation = self.translate()
        thumbnail = translation.thumbnail_path.stat().st_mtime_ns
        self.provider = Provider({**RUSSIAN, "Clinique": "Больница"})
        again = self.translate()
        self.assertEqual(again.pk, translation.pk)
        self.assertEqual(len(self.files()), 2)
        self.assertIn("Больница", again.content)
        self.assertIn("Больница", text_of(again.source_path))
        self.assertGreater(again.thumbnail_path.stat().st_mtime_ns, thumbnail)

        # Also from the trash
        again.delete()
        self.assertEqual(self.translate().pk, translation.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            DocumentFactory(translation_of=self.original, translation_language="ru")

    def test_failure_leaves_nothing_behind(self):
        with (
            mock.patch(
                "paperless_plus.translation.documents._copy_permissions",
                side_effect=OSError("disk full"),
            ),
            self.assertRaises(OSError),
        ):
            translate_document(self.original.pk, "ru")
        self.assertEqual(Document.global_objects.count(), 1)
        self.assertEqual(self.files(), ["Finance/Facture.pdf"])
        self.original.delete()
        with self.assertRaisesRegex(TranslationError, "not exist"):
            translate_document(self.original.pk, "ru")

    def test_trash_and_restore_follow_the_original(self):
        translation = self.translate()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(f"/api/documents/{self.original.pk}/")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(Document.objects.count(), 0)
        self.assertNotIn(translation.pk, self.found())
        trash = self.client.get("/api/trash/").data["results"]
        self.assertEqual([entry["id"] for entry in trash], [self.original.pk])

        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                "/api/trash/",
                {"documents": [self.original.pk], "action": "restore"},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(Document.objects.count(), 2)
        self.assertIn(translation.pk, self.found())

        bulk_edit.delete([self.original.pk])
        self.assertEqual(Document.objects.count(), 0)
        self.assertNotIn(translation.pk, self.found())
        empty_trash([self.original.pk])
        self.assertEqual(Document.global_objects.count(), 0)
        self.assertEqual(self.files(), [])

    def test_deleting_a_translation_keeps_the_original(self):
        translation = self.translate()
        bulk_edit.delete([translation.pk])
        empty_trash([translation.pk])
        self.assertEqual(list(Document.global_objects.all()), [self.original])
        self.assertEqual(self.files(), ["Finance/Facture.pdf"])

    def test_restored_translation_catches_up(self):
        translation = self.translate()
        translation.delete()
        self.save(self.original, title="Rechnung")
        with self.captureOnCommitCallbacks(execute=True):
            translation.restore(strict=False)
        translation.refresh_from_db()
        self.assertEqual(translation.title, "Rechnung_ru")
        self.save(self.original)
        self.assertEqual(
            self.files(),
            ["Finance/Rechnung.pdf", "Finance/Rechnung_ru.pdf"],
        )

    def test_bulk_edit_reaches_the_translation(self):
        translation = self.translate()
        other = Correspondent.objects.create(name="Other")
        archive = StoragePath.objects.create(name="Archive", path="{{ title }}")
        with (
            self.captureOnCommitCallbacks(execute=True),
            mock.patch(
                "documents.bulk_edit.bulk_update_documents.apply_async",
                lambda kwargs, **_: bulk_update_documents(**kwargs),
            ),
        ):
            bulk_edit.set_correspondent([self.original.pk], other.pk)
            bulk_edit.set_storage_path([self.original.pk], archive.pk)
            bulk_edit.remove_tag([self.original.pk], self.tag.pk)
        translation.refresh_from_db()
        self.assertEqual(translation.correspondent, other)
        self.assertEqual(translation.tags.count(), 0)
        self.assertEqual(
            self.files(),
            ["Archive/Facture.pdf", "Archive/Facture_ru.pdf"],
        )

    def test_translations_cannot_become_versions(self):
        translation = self.translate()
        other = DocumentFactory()
        for source in (translation, self.original):
            with self.assertRaisesRegex(ValueError, "translations"):
                bulk_edit.validate_merge_as_versions_state([source, other], other.pk)

    @mock.patch("documents.views.translate_document.apply_async")
    def test_api_request_and_state(self, queue):
        response = self.client.post(self.url, {"language": "ru"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["languages"], ["ru", "en"])
        self.assertEqual(
            queue.call_args.kwargs["kwargs"],
            {
                "document_id": self.original.pk,
                "language": "ru",
                "user_id": self.user.pk,
            },
        )

        task = PaperlessTask.objects.create(
            task_id="a",
            task_type=PaperlessTask.TaskType.TRANSLATE_DOCUMENT,
            trigger_source=PaperlessTask.TriggerSource.WEB_UI,
            status=PaperlessTask.Status.STARTED,
            input_data={"document_id": self.original.pk, "language": "ru"},
        )
        response = self.client.post(self.url, {"language": "ru"}, format="json")
        self.assertEqual(response.data["active"], ["ru"])
        self.assertEqual(queue.call_count, 1)

        # A lost task does not block forever
        PaperlessTask.objects.update(date_created=timezone.now() - timedelta(hours=3))
        self.assertEqual(self.client.get(self.url).data["active"], [])

        task.status = PaperlessTask.Status.FAILURE
        task.result_data = {"error_message": "LibreTranslate is not available"}
        task.save()
        self.assertEqual(
            self.client.get(self.url).data["errors"],
            {"ru": "LibreTranslate is not available"},
        )

        translation = self.translate()
        Document.objects.filter(pk=self.original.pk).update(checksum="changed")
        # The same from the page of the translation
        data = self.client.get(f"/api/documents/{translation.pk}/translations/").data
        self.assertEqual(data["original"]["id"], self.original.pk)
        self.assertEqual(data["language"], "ru")
        self.assertEqual(
            data["translations"],
            [
                {
                    "id": translation.pk,
                    "title": "Facture_ru",
                    "language": "ru",
                    "outdated": True,
                },
            ],
        )

    @mock.patch("documents.views.translate_document.apply_async")
    def test_api_permissions_and_validation(self, queue):
        def post(language="ru"):
            return self.client.post(
                self.url,
                {"language": language},
                format="json",
            ).status_code

        self.assertEqual(post("fr"), status.HTTP_400_BAD_REQUEST)
        with mock.patch.dict("os.environ", {"PAPERLESS_PLUS_TRANSLATE_URL": ""}):
            self.assertEqual(post(), status.HTTP_400_BAD_REQUEST)
            self.assertFalse(self.client.get(self.url).data["enabled"])

        user = UserFactory()
        self.client.force_authenticate(user=user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        user.user_permissions.add(
            *Permission.objects.filter(
                codename__in=["view_document", "add_document", "change_document"],
            ),
        )
        self.client.force_authenticate(user=type(user).objects.get(pk=user.pk))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        set_permissions_for_objects(
            {"view": {"users": [user.pk]}},
            Document,
            [self.original.pk],
        )
        self.client.force_authenticate(user=type(user).objects.get(pk=user.pk))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(post(), status.HTTP_403_FORBIDDEN)
        queue.assert_not_called()

    def test_api_refuses_documents_without_pdf(self):
        Document.objects.filter(pk=self.original.pk).update(mime_type="text/plain")
        response = self.client.post(self.url, {"language": "ru"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("no PDF", str(response.data))
