from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.conf import settings
from django.core.management import call_command
from django.db import IntegrityError
from django.db import transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import Document
from documents.models import StoragePath
from documents.models import StorageSyncRun
from documents.models import Tag
from documents.sanity_checker import check_sanity
from documents.tasks import synchronize_storage
from paperless_ai.matching import match_storage_paths_by_name
from paperless_ai.matching import unambiguous_storage_path_names
from paperless_testing.dirs import DirectoriesMixin
from paperless_testing.factories import DocumentFactory
from paperless_testing.factories import UserFactory

URL = "/api/storage_paths/"


class TestStorageHierarchy(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = UserFactory(superuser=True)
        self.client.force_authenticate(user=self.user)
        self.medical = StoragePath.objects.create(name="Medical", path="{{title}}")
        self.finance = StoragePath.objects.create(name="Finance", path="{{title}}")
        self.year = StoragePath.objects.create(
            name="2026",
            path="{{title}}",
            parent=self.medical,
        )

    def create(self, name, parent=None, owner=None):
        return self.client.post(
            URL,
            {
                "name": name,
                "path": "{{title}}",
                "parent": parent and parent.pk,
                "owner": owner and owner.pk,
            },
            format="json",
        )

    def test_same_name_in_different_branches(self):
        for owner in (None, self.user):
            with self.subTest(owner=owner):
                response = self.create("2026", self.finance, owner)
                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(self.create("2026").status_code, status.HTTP_201_CREATED)

    def test_same_name_among_siblings_is_rejected(self):
        for name, parent in (("2026", self.medical), ("Medical", None)):
            with self.subTest(name=name):
                response = self.create(name, parent)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_database_rejects_duplicate_siblings(self):
        for parent in (None, self.medical):
            for owner in (None, self.user):
                with self.subTest(parent=parent, owner=owner):
                    values = {
                        "name": "Twin",
                        "path": "x",
                        "parent": parent,
                        "owner": owner,
                    }
                    StoragePath.objects.create(**values)
                    with self.assertRaises(IntegrityError), transaction.atomic():
                        StoragePath.objects.create(**values)

    def test_move_into_folder_with_same_name_is_rejected(self):
        other = StoragePath.objects.create(
            name="2026",
            path="{{title}}",
            parent=self.finance,
        )
        response = self.client.patch(
            f"{URL}{other.pk}/",
            {"parent": self.medical.pk},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        other.refresh_from_db()
        self.assertEqual(other.parent, self.finance)

    def test_rename_keeps_working(self):
        response = self.client.patch(
            f"{URL}{self.year.pk}/",
            {"name": "2027", "owner": None},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_ambiguous_name_is_not_matched(self):
        StoragePath.objects.create(name="2026", path="x", parent=self.finance)
        self.assertEqual(
            unambiguous_storage_path_names(["2026", "Medical", "New"], None),
            ["Medical", "New"],
        )
        self.assertEqual(
            match_storage_paths_by_name(["2026", "Medical"], None),
            [self.medical],
        )

    def test_delete_folder_with_subfolders_is_rejected(self):
        response = self.client.delete(f"{URL}{self.medical.pk}/")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("subfolders", str(response.data["error"]))
        self.assertTrue(StoragePath.objects.filter(pk=self.medical.pk).exists())
        response = self.client.delete(f"{URL}{self.year.pk}/")
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)

    def bulk_delete(self, *folders):
        return self.client.post(
            "/api/bulk_edit_objects/",
            {
                "objects": [folder.pk for folder in folders],
                "object_type": "storage_paths",
                "operation": "delete",
            },
            format="json",
        )

    def test_bulk_delete(self):
        response = self.bulk_delete(self.medical, self.finance)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(StoragePath.objects.count(), 3)
        response = self.bulk_delete(self.medical, self.year, self.finance)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(StoragePath.objects.count(), 0)

    def test_owned_folders_do_not_block_the_consume_tree(self):
        private = StoragePath.objects.create(
            name="Private",
            path="x",
            owner=self.user,
        )
        StoragePath.objects.create(name="Shared", path="x", parent=private)
        response = self.client.post(
            f"{URL}consume-tree/",
            {"confirm": True},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["skipped"], ["Private", "Private/Shared"])
        self.assertIn("Medical/2026", response.data["folders"])
        consume = Path(settings.CONSUMPTION_DIR)
        self.assertTrue((consume / "Medical" / "2026").is_dir())
        self.assertFalse((consume / "Private").exists())

    @mock.patch.dict("os.environ", {"PAPERLESS_PLUS_CONSUME_STORAGE_PATHS": "true"})
    def test_removing_the_owner_creates_the_import_folder(self):
        private = StoragePath.objects.create(
            name="Private",
            path="x",
            owner=self.user,
        )
        folder = Path(settings.CONSUMPTION_DIR) / "Private"
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(
                f"{URL}{private.pk}/",
                {"id": private.pk, "owner": None},
                format="json",
            )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(response.data["owner"])
        self.assertTrue(folder.is_dir())

    def test_managed_shortcuts_are_not_orphans(self):
        document = DocumentFactory(filename="a.pdf")
        document.tags.add(Tag.objects.create(name="Bills"))
        Path(settings.ORIGINALS_DIR, "a.pdf").write_bytes(b"content")
        root = Path(settings.ORIGINALS_DIR).parent
        call_command(
            "document_tag_view",
            root=root,
            mode="both",
            apply=True,
            allow_global_view=True,
            stdout=StringIO(),
        )
        self.assertEqual(self.orphans(), [])

        stray = root / "tags" / "Bills" / "stray.lnk"
        stray.write_bytes(b"not managed")
        self.assertEqual(len(self.orphans()), 1)
        stray.unlink()

        # A broken manifest must be reported, not hide files
        (root / "tags" / ".paperless-plus-links.json").write_text("{")
        self.assertEqual(len(self.orphans()), 2)

    @staticmethod
    def orphans():
        return [
            entry["message"]
            for entry in check_sanity()[None]
            if "Orphaned" in entry["message"]
        ]

    def pending_run(self, age):
        run = StorageSyncRun.objects.create(task_id=str(uuid4()))
        StorageSyncRun.objects.filter(pk=run.pk).update(
            created=timezone.now() - age,
        )
        return run

    @mock.patch("documents.views.synchronize_storage.AsyncResult")
    def test_lost_pending_run_is_closed(self, result):
        result.return_value.state = "PENDING"
        for age, state in (
            (timedelta(hours=2), "INTERRUPTED"),
            (timedelta(minutes=5), "PENDING"),
        ):
            with self.subTest(age=age):
                run = self.pending_run(age)
                response = self.client.get(
                    f"{URL}storage-sync-status/",
                    {"task_id": run.task_id},
                )
                self.assertEqual(response.data["state"], state)

    def test_delayed_run_reopens(self):
        run = self.pending_run(timedelta(hours=2))
        self.client.get(f"{URL}storage-sync-history/")
        run.refresh_from_db()
        self.assertEqual(run.state, "INTERRUPTED")
        self.assertEqual(Document.objects.count(), 0)
        synchronize_storage.apply(task_id=run.task_id)
        run.refresh_from_db()
        self.assertEqual(run.state, "SUCCESS")
