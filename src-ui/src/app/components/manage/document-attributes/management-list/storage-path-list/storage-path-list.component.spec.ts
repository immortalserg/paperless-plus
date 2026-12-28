import { DatePipe } from '@angular/common'
import { provideHttpClient, withInterceptorsFromDi } from '@angular/common/http'
import { provideHttpClientTesting } from '@angular/common/http/testing'
import { ComponentFixture, TestBed } from '@angular/core/testing'
import { FormsModule, ReactiveFormsModule } from '@angular/forms'
import {
  NgbModal,
  NgbModalRef,
  NgbPaginationModule,
} from '@ng-bootstrap/ng-bootstrap'
import { of, throwError } from 'rxjs'
import { StoragePath, withFolderPaths } from 'src/app/data/storage-path'
import { IfPermissionsDirective } from 'src/app/directives/if-permissions.directive'
import { SortableDirective } from 'src/app/directives/sortable.directive'
import { StoragePathService } from 'src/app/services/rest/storage-path.service'
import { ToastService } from 'src/app/services/toast.service'
import { PageHeaderComponent } from '../../../../common/page-header/page-header.component'
import { StoragePathListComponent } from './storage-path-list.component'

describe('StoragePathListComponent', () => {
  let component: StoragePathListComponent
  let fixture: ComponentFixture<StoragePathListComponent>
  let storagePathService: StoragePathService

  beforeEach(async () => {
    TestBed.configureTestingModule({
      imports: [
        NgbPaginationModule,
        FormsModule,
        ReactiveFormsModule,
        StoragePathListComponent,
        SortableDirective,
        PageHeaderComponent,
        IfPermissionsDirective,
      ],
      providers: [
        DatePipe,
        provideHttpClient(withInterceptorsFromDi()),
        provideHttpClientTesting(),
      ],
    }).compileComponents()

    storagePathService = TestBed.inject(StoragePathService)
    jest.spyOn(storagePathService, 'listFiltered').mockReturnValue(
      of({
        count: 3,
        all: [1, 2, 3],
        results: [
          {
            id: 1,
            name: 'StoragePath1',
          },
          {
            id: 2,
            name: 'StoragePath2',
          },
          {
            id: 3,
            name: 'StoragePath3',
          },
        ],
      })
    )
    fixture = TestBed.createComponent(StoragePathListComponent)
    component = fixture.componentInstance
    fixture.detectChanges()
  })

  // Tests are included in management-list.component.spec.ts

  it('should use correct delete message', () => {
    expect(component.getDeleteMessage({ id: 1, name: 'StoragePath1' })).toEqual(
      'Do you really want to delete the storage path "StoragePath1"?'
    )
  })

  it('should truncate path if necessary', () => {
    const path: StoragePath = {
      id: 1,
      name: 'StoragePath1',
      path: 'a'.repeat(100),
    }
    expect(component.extraColumns[0].valueFn(path)).toEqual(
      `${'a'.repeat(49)}...`
    )
  })

  describe('folder tree', () => {
    const folders: StoragePath[] = [
      { id: 1, name: 'Medical', parent: null, owner: null },
      { id: 2, name: '2026', parent: 1 },
      { id: 3, name: 'Finance', parent: null },
      { id: 4, name: 'CNS', parent: 2 },
    ]
    const dragEvent = () =>
      ({ preventDefault: jest.fn(), dataTransfer: null }) as any

    beforeEach(() => {
      component.folderTree.set(folders)
      component.treeMode.set(true)
      jest.spyOn(component, 'userCanEdit').mockReturnValue(true)
    })

    it('should order, indent and collapse folders', () => {
      expect(component.visibleFolders().map((f) => f.id)).toEqual([1, 2, 4, 3])
      expect(folders.map((f) => component.getRowDepth(f))).toEqual([0, 1, 0, 2])
      expect(component.hasChildren(folders[0])).toBeTruthy()
      expect(component.hasChildren(folders[2])).toBeFalsy()
      component.toggleFolder(1)
      expect(component.visibleFolders().map((f) => f.id)).toEqual([1, 3])
      component.toggleFolder(1)
      expect(component.visibleFolders()).toHaveLength(4)
    })

    it('should only accept valid drop targets', () => {
      const openSpy = jest
        .spyOn(component, 'openEditDialog')
        .mockImplementation(() => {})
      component.startFolderDrag(dragEvent(), folders[0])
      expect(component.canMoveFolder(1)).toBeFalsy()
      expect(component.canMoveFolder(4)).toBeFalsy()
      expect(component.canMoveFolder(null)).toBeFalsy()
      component.dropFolder(dragEvent(), 4)
      expect(openSpy).not.toHaveBeenCalled()
      component.dropFolder(dragEvent(), 3)
      expect(openSpy).toHaveBeenCalledWith({ ...folders[0], parent: 3 })
      expect(component.draggedFolder()).toBeNull()
    })

    it('should not drag folders which cannot be edited', () => {
      jest.spyOn(component, 'userCanEdit').mockReturnValue(false)
      const event = dragEvent()
      component.startFolderDrag(event, folders[0])
      expect(event.preventDefault).toHaveBeenCalled()
      expect(component.draggedFolder()).toBeNull()
    })
  })

  describe('administration', () => {
    beforeEach(() => {
      jest.spyOn(component, 'canAnalyzeStorage').mockReturnValue(true)
    })

    it('should list folders skipped by folder imports', () => {
      const spy = jest.spyOn(storagePathService, 'consumeTree').mockReturnValue(
        of({
          enabled: true,
          recursive: true,
          folders: ['Medical'],
          skipped: ['Private/2026'],
        })
      )
      component.loadConsumeTree(true)
      expect(spy).not.toHaveBeenCalled()
      component.loadConsumeTree()
      fixture.detectChanges()
      expect(fixture.nativeElement.textContent).toContain('Private/2026')
      component.consumeTreeConfirmed.set(true)
      component.loadConsumeTree(true)
      expect(spy).toHaveBeenLastCalledWith(true)
      spy.mockReturnValue(
        throwError(() => ({ error: { consume_tree: 'Ambiguous' } }))
      )
      component.loadConsumeTree()
      expect(component.consumeTreeError()).toEqual('Ambiguous')
    })

    it('should list and release files which could not be imported', () => {
      const file = {
        path: 'Unknown/a.pdf',
        reason: 'unknown',
        size: 1,
        modified: '2026-12-28T00:00:00Z',
      }
      const listSpy = jest
        .spyOn(storagePathService, 'consumeQuarantine')
        .mockReturnValue(of({ count: 1, results: [file] }))
      component.reloadData()
      expect(listSpy).toHaveBeenCalledTimes(1)
      fixture.detectChanges()
      expect(fixture.nativeElement.textContent).toContain('Unknown/a.pdf')
      const button = (text: string): HTMLButtonElement =>
        Array.from<HTMLButtonElement>(
          fixture.nativeElement.querySelectorAll('button')
        ).find((b) => b.textContent.includes(text))
      expect(button('Import again').disabled).toBeTruthy()

      const releaseSpy = jest
        .spyOn(storagePathService, 'releaseQuarantined')
        .mockReturnValue(of({ count: 0, results: [] }))
      button('Import without folder').click()
      expect(releaseSpy).toHaveBeenCalledWith('Unknown/a.pdf', 'without_folder')
      fixture.detectChanges()
      expect(fixture.nativeElement.textContent).not.toContain('Unknown/a.pdf')

      const toastSpy = jest.spyOn(TestBed.inject(ToastService), 'showError')
      releaseSpy.mockReturnValue(throwError(() => new Error('gone')))
      component.releaseQuarantined(file, 'retry')
      expect(toastSpy).toHaveBeenCalled()
      expect(component.quarantineLoading()).toBeFalsy()

      const reasons = [
        null,
        'unknown',
        'private',
        'ambiguous',
        'no_tag',
        'disabled',
        'unsafe',
      ].map((reason) => component.quarantineReason(reason))
      expect(new Set(reasons).size).toEqual(7)
    })

    it('should mark private folders and make them shared', () => {
      const folders: StoragePath[] = [
        { id: 1, name: 'Medical', parent: null, owner: 3 },
        { id: 2, name: '2026', parent: 1, owner: null },
        { id: 3, name: 'Finance', parent: null, owner: 3 },
        { id: 4, name: 'Shared', parent: null, owner: null },
      ]
      jest.spyOn(component, 'userCanEdit').mockReturnValue(true)
      component.folderTree.set(folders)
      component.treeMode.set(true)
      fixture.detectChanges()
      expect(
        fixture.nativeElement.textContent.match(/Not for import/g)
      ).toHaveLength(3)
      expect(component.privateFolders()).toHaveLength(2)

      let modal: NgbModalRef
      TestBed.inject(NgbModal).activeInstances.subscribe(
        (instances) => (modal = instances[instances.length - 1] ?? modal)
      )
      const reloadSpy = jest.spyOn(component, 'reloadData')
      const treeSpy = jest
        .spyOn(component, 'loadConsumeTree')
        .mockImplementation(() => {})
      const patchSpy = jest
        .spyOn(storagePathService, 'patch')
        .mockImplementation((folder) => of(folder))
      component.openShareDialog([folders[1]])
      expect(modal.componentInstance.messageBold).toEqual('Medical')
      expect(patchSpy).not.toHaveBeenCalled()
      component.consumeTree.set({
        enabled: true,
        recursive: true,
        folders: [],
        skipped: [],
      })
      modal.componentInstance.confirmClicked.emit()
      expect(patchSpy.mock.calls).toEqual([[{ id: 1, owner: null }]])
      expect(reloadSpy).toHaveBeenCalledTimes(1)
      expect(treeSpy).toHaveBeenCalledTimes(1)

      const toastSpy = jest.spyOn(TestBed.inject(ToastService), 'showError')
      patchSpy.mockReturnValue(throwError(() => new Error('conflict')))
      component.openShareDialog(component.privateFolders())
      expect(modal.componentInstance.messageBold).toEqual('Medical, Finance')
      modal.componentInstance.confirmClicked.emit()
      expect(toastSpy).toHaveBeenCalled()
      expect(reloadSpy).toHaveBeenCalledTimes(2)
    })

    it('should synchronize after confirmation and stop polling when done', () => {
      jest.useFakeTimers()
      const syncSpy = jest
        .spyOn(storagePathService, 'synchronizeStorage')
        .mockReturnValue(of({ task_id: 'abc' }))
      const statusSpy = jest
        .spyOn(storagePathService, 'storageSyncStatus')
        .mockReturnValueOnce(of({ state: 'PROGRESS' }))
        .mockReturnValue(of({ state: 'SUCCESS' }))
      component.synchronizeStorage()
      expect(syncSpy).not.toHaveBeenCalled()
      component.syncConfirmed.set(true)
      component.synchronizeStorage()
      jest.advanceTimersByTime(10000)
      expect(statusSpy).toHaveBeenCalledTimes(2)
      expect(component.syncStatus().state).toEqual('SUCCESS')
      jest.useRealTimers()
    })

    it('should show history and offer retry only for runs with documents', () => {
      const run = {
        task_id: 'abc',
        state: 'INTERRUPTED',
        created: '2026-12-27T00:00:00Z',
        finished: null,
        total: 0,
        processed: 0,
        skipped: 0,
        errors: 0,
      }
      const page = { count: 1, next: null, previous: null }
      jest
        .spyOn(storagePathService, 'storageSyncHistory')
        .mockReturnValue(of({ ...page, results: [run] }))
      jest
        .spyOn(storagePathService, 'storageSyncEntries')
        .mockReturnValue(of({ ...page, results: [] }))
      component.loadHistory()
      component.loadEntries(run)
      fixture.detectChanges()
      expect(fixture.nativeElement.textContent).toContain('INTERRUPTED')
      expect(fixture.nativeElement.textContent).not.toContain('Retry failed')
      component.loadEntries({ ...run, total: 2 })
      fixture.detectChanges()
      expect(fixture.nativeElement.textContent).toContain('Retry failed')
    })

    it('should parse the storage plan and report failures', () => {
      const spy = jest
        .spyOn(storagePathService, 'storagePlan')
        .mockReturnValue(of('{"document_id":1,"status":"move"}\n'))
      component.analyzeStorage()
      expect(component.storagePlan()).toHaveLength(1)
      spy.mockReturnValue(of('not json'))
      component.analyzeStorage()
      expect(component.storagePlanError()).toBeTruthy()
    })
  })

  it('should show full folder paths without changing the originals', () => {
    const folders: StoragePath[] = [
      { id: 1, name: 'Medical' },
      { id: 2, name: '2026', parent: 1 },
      { id: 3, name: 'Hidden parent', parent: 99 },
    ]
    expect(withFolderPaths(folders).map((f) => f.name)).toEqual([
      'Medical',
      'Medical / 2026',
      'Hidden parent',
    ])
    expect(folders[1].name).toEqual('2026')
    expect(withFolderPaths(undefined)).toBeUndefined()
  })
})
