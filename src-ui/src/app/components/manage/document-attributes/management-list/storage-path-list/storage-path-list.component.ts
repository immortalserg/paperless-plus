import { DatePipe, JsonPipe, NgClass, NgTemplateOutlet } from '@angular/common'
import { Component, inject, signal } from '@angular/core'
import { FormsModule, ReactiveFormsModule } from '@angular/forms'
import { RouterModule } from '@angular/router'
import {
  NgbDropdownModule,
  NgbModal,
  NgbPaginationModule,
} from '@ng-bootstrap/ng-bootstrap'
import {
  concatMap,
  exhaustMap,
  from,
  Observable,
  takeUntil,
  takeWhile,
  timer,
  toArray,
} from 'rxjs'
import { BootstrapIconComponent } from 'src/app/components/common/bootstrap-icon/bootstrap-icon.component'
import { ConfirmDialogComponent } from 'src/app/components/common/confirm-dialog/confirm-dialog.component'
import { StoragePathEditDialogComponent } from 'src/app/components/common/edit-dialog/storage-path-edit-dialog/storage-path-edit-dialog.component'
import { FILTER_HAS_STORAGE_PATH_ANY } from 'src/app/data/filter-rule-type'
import { StoragePath, withFolderPaths } from 'src/app/data/storage-path'
import { IfPermissionsDirective } from 'src/app/directives/if-permissions.directive'
import { SortableDirective } from 'src/app/directives/sortable.directive'
import {
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import {
  ConsumeQuarantine,
  ConsumeTree,
  QuarantinedFile,
  StoragePathService,
  StorageSyncEntry,
  StorageSyncPage,
  StorageSyncRun,
  StorageSyncStatus,
} from 'src/app/services/rest/storage-path.service'
import { ToastService } from 'src/app/services/toast.service'
import { ManagementListComponent } from '../management-list.component'

interface StoragePlanEntry {
  document_id: number
  archive: boolean
  source: string
  target?: string
  status: string
}

@Component({
  selector: 'pngx-storage-path-list',
  templateUrl: './storage-path-list.component.html',
  styleUrls: ['./../management-list.component.scss'],
  imports: [
    SortableDirective,
    IfPermissionsDirective,
    FormsModule,
    ReactiveFormsModule,
    RouterModule,
    DatePipe,
    JsonPipe,
    NgClass,
    NgTemplateOutlet,
    NgbDropdownModule,
    NgbPaginationModule,
    BootstrapIconComponent,
  ],
})
export class StoragePathListComponent extends ManagementListComponent<StoragePath> {
  private readonly storageService = inject(StoragePathService)
  private readonly storagePermissions = inject(PermissionsService)
  private readonly shareModal = inject(NgbModal)
  private readonly shareToasts = inject(ToastService)
  readonly consumeTree = signal<ConsumeTree | null>(null)
  readonly consumeTreeLoading = signal(false)
  readonly consumeTreeError = signal('')
  readonly consumeTreeConfirmed = signal(false)

  loadConsumeTree(apply = false) {
    if (this.consumeTreeLoading() || (apply && !this.consumeTreeConfirmed()))
      return
    this.consumeTreeLoading.set(true)
    this.consumeTreeError.set('')
    this.consumeTreeConfirmed.set(false)
    this.storageService
      .consumeTree(apply)
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe({
        next: (result) => {
          this.consumeTree.set(result)
          this.consumeTreeLoading.set(false)
        },
        error: (error) => {
          this.consumeTreeError.set(
            String(error.error?.consume_tree || error.message || 'Error')
          )
          this.consumeTreeLoading.set(false)
        },
      })
  }

  readonly quarantine = signal<ConsumeQuarantine | null>(null)
  readonly quarantineLoading = signal(false)

  loadQuarantine() {
    if (this.quarantineLoading() || !this.canAnalyzeStorage()) return
    this.updateQuarantine(this.storageService.consumeQuarantine())
  }

  releaseQuarantined(
    file: QuarantinedFile,
    action: 'retry' | 'without_folder'
  ) {
    if (this.quarantineLoading()) return
    this.updateQuarantine(
      this.storageService.releaseQuarantined(file.path, action)
    )
  }

  private updateQuarantine(request: Observable<ConsumeQuarantine>) {
    this.quarantineLoading.set(true)
    request.pipe(takeUntil(this.unsubscribeNotifier)).subscribe({
      next: (result) => {
        this.quarantine.set(result)
        this.quarantineLoading.set(false)
      },
      error: (error) => {
        this.quarantineLoading.set(false)
        this.shareToasts.showError(
          $localize`Error while accessing files which could not be imported`,
          error
        )
      },
    })
  }

  quarantineReason(reason: string | null): string {
    switch (reason) {
      case null:
        return $localize`The folder can be used now`
      case 'unknown':
        return $localize`The folder does not exist in Paperless`
      case 'private':
        return $localize`The folder or tag has an owner`
      case 'ambiguous':
        return $localize`Several folders or tags match`
      case 'no_tag':
        return $localize`No tag folder was selected`
      case 'disabled':
        return $localize`Import by tags is disabled`
      default:
        return $localize`The folder cannot be used`
    }
  }

  /** The folder and its ancestors which have an owner and so block its import. */
  ownedFolders(folder: StoragePath): StoragePath[] {
    const owned: StoragePath[] = []
    const seen = new Set<number>()
    let current = folder
    while (current && !seen.has(current.id)) {
      seen.add(current.id)
      if (current.owner != null) owned.push(current)
      const parent = current.parent
      current = this.folderTree().find((item) => item.id === parent)
    }
    return owned
  }

  privateFolders(): StoragePath[] {
    return this.folderTree().filter((folder) => folder.owner != null)
  }

  openShareDialog(folders: StoragePath[]) {
    const owned = new Map(
      folders
        .flatMap((folder) => this.ownedFolders(folder))
        .map((folder) => [folder.id, folder])
    )
    const names = withFolderPaths(this.folderTree())
      .filter((folder) => owned.has(folder.id))
      .map((folder) => folder.name)
    const modal = this.shareModal.open(ConfirmDialogComponent, {
      backdrop: 'static',
    })
    const dialog = modal.componentInstance
    dialog.title = $localize`Make folders shared`
    dialog.messageBold = names.join(', ')
    dialog.message = $localize`The owner will be removed. Every user who may view storage paths will see these folders, and they can be used for import. Permissions of documents do not change.`
    dialog.btnClass = 'btn-primary'
    dialog.btnCaption = $localize`Make shared`
    dialog.confirmClicked.subscribe(() => {
      dialog.buttonsEnabled.set(false)
      from(owned.keys())
        .pipe(
          concatMap((id) => this.service.patch({ id, owner: null })),
          toArray(),
          takeUntil(this.unsubscribeNotifier)
        )
        .subscribe({
          next: () => {
            modal.close()
            this.refreshSharedFolders()
          },
          error: (error) => {
            modal.close()
            this.shareToasts.showError(
              $localize`Error while making folders shared`,
              error
            )
            // Some of the folders may have been changed already
            this.refreshSharedFolders()
          },
        })
    })
  }

  private refreshSharedFolders() {
    this.reloadData()
    if (this.consumeTree()) this.loadConsumeTree()
  }

  readonly storagePlan = signal<StoragePlanEntry[] | null>(null)
  readonly storagePlanLoading = signal(false)
  readonly storagePlanError = signal(false)

  readonly syncConfirmed = signal(false)
  readonly syncSubmitting = signal(false)
  readonly syncTaskId = signal('')
  readonly syncError = signal(false)
  readonly syncStatus = signal<StorageSyncStatus | null>(null)

  readonly history = signal<StorageSyncPage<StorageSyncRun> | null>(null)
  readonly historyPage = signal(1)
  readonly historyLoading = signal(false)
  readonly historyError = signal(false)
  readonly selectedRun = signal<StorageSyncRun | null>(null)
  readonly entries = signal<StorageSyncPage<StorageSyncEntry> | null>(null)
  readonly entriesPage = signal(1)
  readonly entriesLoading = signal(false)
  readonly entriesError = signal(false)

  loadHistory(page = 1) {
    if (this.historyLoading()) return
    this.historyLoading.set(true)
    this.historyError.set(false)
    this.storageService
      .storageSyncHistory(page)
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe({
        next: (result) => {
          this.history.set(result)
          this.historyPage.set(page)
          this.historyLoading.set(false)
        },
        error: () => {
          this.historyError.set(true)
          this.historyLoading.set(false)
        },
      })
  }

  loadEntries(run: StorageSyncRun, page = 1) {
    if (this.entriesLoading()) return
    this.selectedRun.set(run)
    this.entries.set(null)
    this.entriesLoading.set(true)
    this.entriesError.set(false)
    this.storageService
      .storageSyncEntries(run.task_id, page)
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe({
        next: (result) => {
          this.entries.set(result)
          this.entriesPage.set(page)
          this.entriesLoading.set(false)
        },
        error: () => {
          this.entriesError.set(true)
          this.entriesLoading.set(false)
        },
      })
  }

  pollStorageSync(taskId: string) {
    timer(0, 2000)
      .pipe(
        exhaustMap(() => this.storageService.storageSyncStatus(taskId)),
        takeWhile(
          (result) =>
            ![
              'SUCCESS',
              'FAILURE',
              'REVOKED',
              'INTERRUPTED',
              'SKIPPED',
            ].includes(result.state),
          true
        ),
        takeUntil(this.unsubscribeNotifier)
      )
      .subscribe({
        next: (result) => this.syncStatus.set(result),
        error: () => this.syncError.set(true),
      })
  }

  synchronizeStorage(retryTaskId?: string) {
    if (!this.syncConfirmed() || this.syncSubmitting()) return
    this.syncConfirmed.set(false)
    this.syncSubmitting.set(true)
    this.syncError.set(false)
    this.storageService
      .synchronizeStorage(retryTaskId)
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe({
        next: (result) => {
          this.syncTaskId.set(result.task_id)
          this.pollStorageSync(result.task_id)
          this.syncSubmitting.set(false)
        },
        error: () => {
          this.syncError.set(true)
          this.syncSubmitting.set(false)
        },
      })
  }

  canAnalyzeStorage(): boolean {
    return this.storagePermissions.isSuperUser()
  }

  analyzeStorage() {
    this.storagePlanLoading.set(true)
    this.storagePlanError.set(false)
    this.storagePlan.set(null)
    this.storageService
      .storagePlan()
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe({
        next: (result) => {
          try {
            this.storagePlan.set(
              result
                .split('\n')
                .filter((line) => line.trim())
                .map((line) => JSON.parse(line))
            )
          } catch {
            this.storagePlanError.set(true)
          }
          this.storagePlanLoading.set(false)
        },
        error: () => {
          this.storagePlanError.set(true)
          this.storagePlanLoading.set(false)
        },
      })
  }

  readonly folderTree = signal<StoragePath[]>([])
  readonly collapsedFolders = signal<Set<number>>(new Set())
  readonly treeMode = signal(false)

  override reloadData(extraParams: { [key: string]: any } = null) {
    super.reloadData(extraParams)
    // Changed folders may allow to import more files
    this.loadQuarantine()
    this.service
      .listAll()
      .pipe(takeUntil(this.unsubscribeNotifier))
      .subscribe((result) => this.folderTree.set(result.results))
  }

  readonly draggedFolder = signal<StoragePath | null>(null)

  startFolderDrag(event: DragEvent, folder: StoragePath) {
    if (!this.userCanEdit(folder)) {
      event.preventDefault()
      return
    }
    this.draggedFolder.set(folder)
    event.dataTransfer?.setData('text/plain', String(folder.id))
  }

  canMoveFolder(parent: number | null): boolean {
    const folder = this.draggedFolder()
    if (!folder || !this.userCanEdit(folder)) return false
    if ((folder.parent ?? null) === parent) return false
    const seen = new Set([folder.id])
    while (parent != null) {
      if (seen.has(parent)) return false
      seen.add(parent)
      const ancestor = this.folderTree().find((item) => item.id === parent)
      if (!ancestor) return false
      parent = ancestor.parent ?? null
    }
    return true
  }

  allowFolderDrop(event: DragEvent, parent: number | null) {
    if (this.canMoveFolder(parent)) event.preventDefault()
  }

  dropFolder(event: DragEvent, parent: number | null) {
    event.preventDefault()
    if (!this.canMoveFolder(parent)) return
    const folder = this.draggedFolder()
    this.draggedFolder.set(null)
    this.openEditDialog({ ...folder, parent })
  }

  toggleFolder(id: number) {
    this.collapsedFolders.update((current) => {
      const next = new Set(current)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  hasChildren(folder: StoragePath): boolean {
    return this.folderTree().some((child) => child.parent === folder.id)
  }

  visibleFolders(): StoragePath[] {
    const folders = this.filterData(this.folderTree())
    const byId = new Map(folders.map((folder) => [folder.id, folder]))
    return folders.filter((folder) => {
      const seen = new Set([folder.id])
      let parent = folder.parent
      while (parent != null && !seen.has(parent)) {
        if (this.collapsedFolders().has(parent)) return false
        seen.add(parent)
        parent = byId.get(parent)?.parent
      }
      return true
    })
  }

  constructor() {
    super()
    this.service = inject(StoragePathService)
    this.editDialogComponent = StoragePathEditDialogComponent
    this.filterRuleType = FILTER_HAS_STORAGE_PATH_ANY
    this.typeName = $localize`storage path`
    this.typeNamePlural = $localize`storage paths`
    this.permissionType = PermissionType.StoragePath
    this.extraColumns = [
      {
        key: 'path',
        name: $localize`Path`,
        hideOnMobile: true,
        monospace: true,
        valueFn: (c: StoragePath) => {
          return `${c.path?.slice(0, 49)}${c.path?.length > 50 ? '...' : ''}`
        },
      },
    ]
  }

  protected override filterData(data: StoragePath[]): StoragePath[] {
    const ids = new Set(data.map((folder) => folder.id))
    const visited = new Set<number>()
    const ordered: StoragePath[] = []
    const visit = (folder: StoragePath) => {
      if (visited.has(folder.id)) return
      visited.add(folder.id)
      ordered.push(folder)
      data.filter((child) => child.parent === folder.id).forEach(visit)
    }
    data.filter((folder) => !ids.has(folder.parent)).forEach(visit)
    data.forEach(visit)
    return ordered
  }

  override getRowDepth(folder: StoragePath): number {
    const seen = new Set([folder.id])
    let parent = folder.parent
    let depth = 0
    while (parent != null && !seen.has(parent)) {
      const ancestor = (this.treeMode() ? this.folderTree() : this.data()).find(
        (item) => item.id === parent
      )
      if (!ancestor) break
      seen.add(parent)
      depth++
      parent = ancestor.parent
    }
    return depth
  }

  getDeleteMessage(object: StoragePath) {
    return $localize`Do you really want to delete the storage path "${object.name}"?`
  }
}
