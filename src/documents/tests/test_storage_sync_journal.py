from unittest import mock
from uuid import uuid4

from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import StorageSyncEntry
from documents.models import StorageSyncRun
from paperless_testing.factories import UserFactory


class TestStorageSyncJournal(APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=UserFactory(superuser=True))
        self.run = StorageSyncRun.objects.create(
            task_id=str(uuid4()),
            state="SUCCESS",
            total=2,
            processed=1,
            errors=1,
        )
        StorageSyncEntry.objects.create(
            run=self.run,
            document_id=1,
            state="VERIFIED",
        )
        StorageSyncEntry.objects.create(
            run=self.run,
            document_id=2,
            state="ERROR",
            before={"2": {"filename": "old.pdf"}},
        )

    def test_history(self):
        response = self.client.get("/api/storage_paths/storage-sync-history/")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["results"][0]["task_id"], self.run.task_id)

    def test_filtered_entries(self):
        response = self.client.get(
            "/api/storage_paths/storage-sync-entries/",
            {"task_id": self.run.task_id, "state": "ERROR"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 1)
        self.assertEqual(response.data["results"][0]["document_id"], 2)

    def test_persistent_status(self):
        response = self.client.get(
            "/api/storage_paths/storage-sync-status/",
            {"task_id": self.run.task_id},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["state"], "SUCCESS")
        self.assertEqual(response.data["details"]["errors"], 1)

    def test_retry_requires_confirmation(self):
        response = self.client.post(
            "/api/storage_paths/storage-sync/",
            {"retry_task_id": self.run.task_id},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    @mock.patch("documents.views.synchronize_storage.apply_async")
    def test_retry_registers_new_run(self, enqueue):
        response = self.client.post(
            "/api/storage_paths/storage-sync/",
            {"confirm": True, "retry_task_id": self.run.task_id},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        task_id = response.data["task_id"]
        self.assertTrue(StorageSyncRun.objects.filter(task_id=task_id).exists())
        enqueue.assert_called_once_with(
            kwargs={"retry_task_id": self.run.task_id},
            task_id=task_id,
        )

    def test_non_admin_cannot_read_journal(self):
        self.client.force_authenticate(user=UserFactory())
        response = self.client.get("/api/storage_paths/storage-sync-history/")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
