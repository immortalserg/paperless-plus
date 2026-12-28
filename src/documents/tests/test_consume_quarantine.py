from pathlib import Path
from unittest import mock

from django.conf import settings
from rest_framework import status
from rest_framework.test import APITestCase
from watchfiles import Change

from documents.consume_quarantine import MAX_LISTED
from documents.consume_quarantine import QUARANTINE_DIR
from documents.management.commands.document_consumer import Command
from documents.management.commands.document_consumer import ConsumerFilter
from documents.management.commands.document_consumer import _consume_file
from documents.models import StoragePath
from documents.models import Tag
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import UserFactory

URL = "/api/storage_paths/consume-quarantine/"
CONSUMER = "documents.management.commands.document_consumer"


class TestConsumeQuarantine(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch(f"{CONSUMER}.db.close_old_connections"))
        self.enterContext(
            mock.patch.dict(
                "os.environ",
                {
                    "PAPERLESS_PLUS_CONSUME_STORAGE_PATHS": "true",
                    "PAPERLESS_PLUS_CONSUME_TAG_PATHS": "true",
                },
            ),
        )
        self.queue = self.enterContext(
            mock.patch(f"{CONSUMER}.consume_file.apply_async"),
        )
        self.user = UserFactory(superuser=True)
        self.client.force_authenticate(user=self.user)
        self.consume = Path(settings.CONSUMPTION_DIR).resolve()
        self.quarantine = self.consume / QUARANTINE_DIR
        self.medical = StoragePath.objects.create(name="Medical", path="x")

    def drop(self, name, content="content"):
        """Drop a file into the consumption directory and let the consumer see it."""
        path = self.consume / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return _consume_file(path, self.consume, subdirs_as_tags=False)

    def files(self):
        return sorted(
            str(path.relative_to(self.consume))
            for path in self.consume.rglob("*")
            if path.is_file()
        )

    def post(self, path, action="retry"):
        return self.client.post(URL, {"path": path, "action": action}, format="json")

    def test_reasons(self):
        StoragePath.objects.create(name="Private", path="x", owner=self.user)
        StoragePath.objects.create(name="A:B", path="x")
        StoragePath.objects.create(name="A-B", path="x")
        Tag.objects.create(name="Mine", owner=self.user)
        for folder, reason in {
            "Unknown": "unknown",
            "Medical/Unknown": "unknown",
            "Private": "private",
            "A-B": "ambiguous",
            "by-tags": "no_tag",
            "by-tags/Unknown": "unknown",
            "by-tags/Mine": "private",
        }.items():
            with self.subTest(folder=folder):
                self.assertFalse(self.drop(f"{folder}/a.pdf"))
                self.assertTrue((self.quarantine / folder / "a.pdf").is_file())
                self.assertFalse((self.consume / folder / "a.pdf").exists())
                listed = {
                    entry["path"]: entry["reason"]
                    for entry in self.client.get(URL).data["results"]
                }
                self.assertEqual(listed[f"{folder}/a.pdf"], reason)
        self.queue.assert_not_called()

    def test_known_folders_are_not_quarantined(self):
        for name in ("Medical/a.pdf", "unfiled/a.pdf", "a.pdf"):
            self.assertTrue(self.drop(name))
        self.assertFalse(self.quarantine.exists())

    def test_nothing_is_overwritten(self):
        for content in ("first", "second"):
            self.drop("Unknown/a.pdf", content)
        self.assertEqual(
            (self.quarantine / "Unknown/a.pdf").read_text(),
            "first",
        )
        self.assertEqual(
            (self.quarantine / "Unknown/a (1).pdf").read_text(),
            "second",
        )

    def test_quarantine_is_never_consumed(self):
        self.drop("Unknown/a.pdf")
        path = self.quarantine / "Unknown/a.pdf"
        self.assertFalse(_consume_file(path, self.consume, subdirs_as_tags=False))
        with self.settings(CONSUMER_RECURSIVE=True, CONSUMER_IGNORE_DIRS=[]):
            Command().handle(directory=str(self.consume), oneshot=True)
        self.queue.assert_not_called()
        self.assertTrue(path.is_file())
        consumer_filter = ConsumerFilter(ignore_dirs=[QUARANTINE_DIR])
        self.assertFalse(consumer_filter(Change.added, str(path)))

    def test_symlinked_quarantine_is_refused(self):
        outside = Path(self.dirs.scratch_dir) / "outside"
        outside.mkdir()
        self.quarantine.symlink_to(outside, target_is_directory=True)
        self.drop("Unknown/a.pdf")
        self.assertEqual(list(outside.iterdir()), [])
        self.assertTrue((self.consume / "Unknown/a.pdf").is_file())
        self.assertEqual(self.client.get(URL).data["count"], 0)

    def test_retry_after_the_folder_was_created(self):
        self.drop("Medical/2026/a.pdf")
        response = self.post("Medical/2026/a.pdf")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data["reason"], "unknown")
        self.assertTrue((self.quarantine / "Medical/2026/a.pdf").is_file())

        StoragePath.objects.create(name="2026", path="x", parent=self.medical)
        self.assertIsNone(self.client.get(URL).data["results"][0]["reason"])
        response = self.post("Medical/2026/a.pdf")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"count": 0, "results": []})
        self.assertEqual(self.files(), ["Medical/2026/a.pdf"])
        self.assertFalse(self.quarantine.exists())

    def test_import_without_folder(self):
        self.drop("Unknown/a.pdf")
        self.drop("Unknown/b.pdf")
        (self.consume / "a.pdf").write_text("waiting")
        response = self.post("Unknown/a.pdf", "without_folder")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.files(),
            [f"{QUARANTINE_DIR}/Unknown/b.pdf", "a (1).pdf", "a.pdf"],
        )
        self.assertEqual((self.consume / "a.pdf").read_text(), "waiting")

    def test_invalid_requests(self):
        self.drop("Unknown/a.pdf")
        secret = self.consume.parent / "secret.pdf"
        secret.touch()
        (self.quarantine / "link.pdf").symlink_to(secret)
        for path in (
            "../../secret.pdf",
            str(secret),
            "link.pdf",
            "Unknown",
            "",
            "missing.pdf",
            "nul\0.pdf",
        ):
            with self.subTest(path=path):
                response = self.post(path, "without_folder")
                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertTrue(secret.is_file())
        response = self.post("Unknown/a.pdf", "delete")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.client.get(URL).data["count"], 1)

    def test_only_superusers(self):
        self.drop("Unknown/a.pdf")
        self.client.force_authenticate(user=UserFactory())
        self.assertEqual(self.client.get(URL).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(
            self.post("Unknown/a.pdf", "without_folder").status_code,
            status.HTTP_403_FORBIDDEN,
        )

    def test_long_lists_are_limited(self):
        folder = self.quarantine / "Unknown"
        folder.mkdir(parents=True)
        for number in range(MAX_LISTED + 2):
            (folder / f"{number}.pdf").touch()
        data = self.client.get(URL).data
        self.assertEqual(data["count"], MAX_LISTED + 2)
        self.assertEqual(len(data["results"]), MAX_LISTED)
