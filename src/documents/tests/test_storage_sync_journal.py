from unittest import mock
from uuid import uuid4

from rest_framework import status
from rest_framework.test import APITestCase

from documents.models import Document
from documents.models import StorageSyncEntry
from documents.models import StorageSyncRun
from documents.tasks import _synchronize_storage
from documents.tasks import synchronize_storage
from paperless_testing.dirs import DirectoriesMixin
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


class TestStorageSyncWorker(DirectoriesMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.first = Document.objects.create(
            title="First",
            filename="first.pdf",
            mime_type="application/pdf",
            checksum="first",
        )
        self.second = Document.objects.create(
            title="Second",
            filename="second.pdf",
            mime_type="application/pdf",
            checksum="second",
        )
        self.task = mock.Mock()
        self.task.request.id = str(uuid4())

    @mock.patch("documents.tasks._storage_files_verified", return_value=True)
    @mock.patch("documents.tasks.move_files_for_document")
    def test_selective_retry(self, mover, verifier):
        previous = StorageSyncRun.objects.create(
            task_id=str(uuid4()),
            state="SUCCESS",
        )
        StorageSyncEntry.objects.create(
            run=previous,
            document_id=self.first.pk,
            state="VERIFIED",
        )
        StorageSyncEntry.objects.create(
            run=previous,
            document_id=self.second.pk,
            state="ERROR",
        )
        result = _synchronize_storage(self.task, previous.task_id)
        mover.assert_called_once_with(self.second.pk)
        verifier.assert_called_once_with(self.second.pk)
        self.assertEqual(result, {"processed": 1, "skipped": 0, "errors": 0})
        run = StorageSyncRun.objects.get(task_id=self.task.request.id)
        self.assertEqual(run.state, "SUCCESS")
        self.assertEqual(run.entries.get().state, "VERIFIED")
        self.assertEqual(
            run.entries.get().before[str(self.second.pk)]["filename"],
            "second.pdf",
        )

    @mock.patch("documents.tasks._storage_files_verified", return_value=False)
    @mock.patch("documents.tasks.move_files_for_document")
    def test_verification_failure(self, mover, verifier):
        result = _synchronize_storage(self.task)
        self.assertEqual(result["errors"], 2)
        run = StorageSyncRun.objects.get(task_id=self.task.request.id)
        self.assertEqual(run.entries.filter(state="ERROR").count(), 2)
        self.assertEqual(run.errors, 2)
        self.assertEqual(mover.call_count, 2)
        self.assertEqual(verifier.call_count, 2)

    @mock.patch("documents.tasks._synchronize_storage", return_value={})
    def test_interrupted_run_reconciled(self, worker):
        previous = StorageSyncRun.objects.create(
            task_id=str(uuid4()),
            state="STARTED",
        )
        entry = StorageSyncEntry.objects.create(
            run=previous,
            document_id=self.first.pk,
            state="STARTED",
        )
        synchronize_storage.apply(task_id=self.task.request.id).get()
        previous.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(previous.state, "INTERRUPTED")
        self.assertIsNotNone(previous.finished)
        self.assertEqual(entry.state, "INTERRUPTED")
        worker.assert_called_once()
