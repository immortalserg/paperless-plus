import { Injectable } from '@angular/core'
import { Observable } from 'rxjs'
import { StoragePath } from 'src/app/data/storage-path'
import { AbstractNameFilterService } from './abstract-name-filter-service'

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

@Injectable({
  providedIn: 'root',
})
export class StoragePathService extends AbstractNameFilterService<StoragePath> {
  constructor() {
    super()
    this.resourceName = 'storage_paths'
  }

  public synchronizeStorage(): Observable<{ task_id: string }> {
    return this.http.post<{ task_id: string }>(
      `${this.getResourceUrl()}storage-sync/`,
      { confirm: true }
    )
  }

  public storageSyncStatus(taskId: string): Observable<StorageSyncStatus> {
    return this.http.get<StorageSyncStatus>(
      `${this.getResourceUrl()}storage-sync-status/`,
      { params: { task_id: taskId } }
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
