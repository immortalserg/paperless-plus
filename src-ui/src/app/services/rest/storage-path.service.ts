import { Injectable } from '@angular/core'
import { Observable } from 'rxjs'
import { StoragePath } from 'src/app/data/storage-path'
import { AbstractNameFilterService } from './abstract-name-filter-service'

export interface ConsumeTree {
  enabled: boolean
  recursive: boolean
  folders: string[]
  skipped: string[]
}

export interface QuarantinedFile {
  path: string
  reason: string | null
  size: number
  modified: string
}

export interface ConsumeQuarantine {
  count: number
  results: QuarantinedFile[]
}

export interface StorageSyncStatus {
  state: string
  details?: {
    current?: number
    total?: number
    processed?: number
    skipped?: number
    errors?: number
    already_running?: number
  }
}

export interface StorageSyncRun {
  task_id: string
  state: string
  created: string
  finished: string | null
  total: number
  processed: number
  skipped: number
  errors: number
}

export interface StorageSyncEntry {
  document_id: number
  state: string
  before: Record<string, { filename: string; archive_filename: string | null }>
  after: Record<string, { filename: string; archive_filename: string | null }>
  created: string
}

export interface StorageSyncPage<T> {
  count: number
  next: string | null
  previous: string | null
  results: T[]
}

@Injectable({
  providedIn: 'root',
})
export class StoragePathService extends AbstractNameFilterService<StoragePath> {
  constructor() {
    super()
    this.resourceName = 'storage_paths'
  }

  public synchronizeStorage(
    retryTaskId?: string
  ): Observable<{ task_id: string }> {
    return this.http.post<{ task_id: string }>(
      `${this.getResourceUrl()}storage-sync/`,
      { confirm: true, retry_task_id: retryTaskId }
    )
  }

  public storageSyncStatus(taskId: string): Observable<StorageSyncStatus> {
    return this.http.get<StorageSyncStatus>(
      `${this.getResourceUrl()}storage-sync-status/`,
      { params: { task_id: taskId } }
    )
  }

  public storageSyncHistory(
    page = 1
  ): Observable<StorageSyncPage<StorageSyncRun>> {
    return this.http.get<StorageSyncPage<StorageSyncRun>>(
      `${this.getResourceUrl()}storage-sync-history/`,
      { params: { page } }
    )
  }

  public storageSyncEntries(
    taskId: string,
    page = 1
  ): Observable<StorageSyncPage<StorageSyncEntry>> {
    return this.http.get<StorageSyncPage<StorageSyncEntry>>(
      `${this.getResourceUrl()}storage-sync-entries/`,
      { params: { task_id: taskId, page } }
    )
  }

  public consumeTree(apply = false): Observable<ConsumeTree> {
    const url = `${this.getResourceUrl()}consume-tree/`
    return apply
      ? this.http.post<ConsumeTree>(url, { confirm: true })
      : this.http.get<ConsumeTree>(url)
  }

  public consumeQuarantine(): Observable<ConsumeQuarantine> {
    return this.http.get<ConsumeQuarantine>(
      `${this.getResourceUrl()}consume-quarantine/`
    )
  }

  public releaseQuarantined(
    path: string,
    action: 'retry' | 'without_folder'
  ): Observable<ConsumeQuarantine> {
    return this.http.post<ConsumeQuarantine>(
      `${this.getResourceUrl()}consume-quarantine/`,
      { path, action }
    )
  }

  public storagePlan(): Observable<string> {
    return this.http.get(`${this.getResourceUrl()}storage-plan/`, {
      responseType: 'text',
    })
  }

  public testPath(path: string, documentID: number): Observable<any> {
    return this.http.post<string>(`${this.getResourceUrl()}test/`, {
      path,
      document: documentID,
    })
  }
}
