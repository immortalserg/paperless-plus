import { ComponentFixture, TestBed } from '@angular/core/testing'
import { provideRouter } from '@angular/router'
import { of, throwError } from 'rxjs'
import { DocumentTranslations } from 'src/app/data/document'
import { PermissionsService } from 'src/app/services/permissions.service'
import { DocumentService } from 'src/app/services/rest/document.service'
import { ToastService } from 'src/app/services/toast.service'
import { DocumentTranslationDropdownComponent } from './document-translation-dropdown.component'

const STATE: DocumentTranslations = {
  enabled: true,
  languages: ['ru', 'en'],
  original: { id: 1, title: 'Facture' },
  language: '',
  translations: [],
  active: [],
  errors: {},
}
const DONE: DocumentTranslations = {
  ...STATE,
  translations: [
    { id: 2, title: 'Facture_ru', language: 'ru', outdated: true },
  ],
}

describe('DocumentTranslationDropdownComponent', () => {
  let fixture: ComponentFixture<DocumentTranslationDropdownComponent>
  let component: DocumentTranslationDropdownComponent
  let documentService: { getTranslations: jest.Mock; translate: jest.Mock }
  let toastService: { showError: jest.Mock }

  const text = () => fixture.nativeElement.textContent
  const buttons = (label: string): HTMLButtonElement[] =>
    Array.from<HTMLButtonElement>(
      fixture.nativeElement.querySelectorAll('.dropdown-menu button')
    ).filter((button) => button.textContent.trim() === label)

  function open(state: DocumentTranslations, canTranslate = true) {
    documentService.getTranslations.mockReturnValue(of(state))
    fixture = TestBed.createComponent(DocumentTranslationDropdownComponent)
    component = fixture.componentInstance
    fixture.componentRef.setInput('documentId', 1)
    fixture.componentRef.setInput('canTranslate', canTranslate)
    fixture.detectChanges()
  }

  beforeEach(() => {
    jest.useFakeTimers()
    documentService = { getTranslations: jest.fn(), translate: jest.fn() }
    toastService = { showError: jest.fn() }
    TestBed.configureTestingModule({
      imports: [DocumentTranslationDropdownComponent],
      providers: [
        provideRouter([]),
        { provide: DocumentService, useValue: documentService },
        { provide: ToastService, useValue: toastService },
        {
          provide: PermissionsService,
          useValue: { currentUserCan: () => true },
        },
      ],
    })
  })

  afterEach(() => jest.useRealTimers())

  it('should be hidden if translation is not configured', () => {
    open({ ...STATE, enabled: false, languages: [] })
    expect(fixture.nativeElement.querySelector('button')).toBeNull()
  })

  it('should request a translation and wait until it is finished', () => {
    open(STATE)
    expect(buttons('Translate')).toHaveLength(2)
    documentService.translate.mockReturnValue(of({ ...STATE, active: ['ru'] }))
    buttons('Translate')[0].click()
    fixture.detectChanges()
    expect(documentService.translate).toHaveBeenCalledWith(1, 'ru')
    expect(buttons('Translate')).toHaveLength(1)

    documentService.getTranslations.mockReturnValue(of(DONE))
    jest.advanceTimersByTime(20000)
    fixture.detectChanges()
    // Once when opened and once more until nothing is running
    expect(documentService.getTranslations).toHaveBeenCalledTimes(2)
    expect(text()).toContain('Russian')
    expect(text()).toContain('Outdated')
    expect(buttons('Translate again')).toHaveLength(1)
    expect(
      fixture.nativeElement.querySelector('a[href="/documents/2"]')
    ).not.toBeNull()
  })

  it('should show errors', () => {
    open({ ...STATE, errors: { ru: 'LibreTranslate is not available' } })
    expect(text()).toContain('LibreTranslate is not available')
    documentService.translate.mockReturnValue(
      throwError(() => new Error('no PDF'))
    )
    component.translate('ru')
    expect(toastService.showError).toHaveBeenCalled()
    expect(component.requesting()).toBeFalsy()
  })

  it('should only show existing translations to readers', () => {
    open(DONE, false)
    expect(buttons('Translate')).toHaveLength(0)
    expect(buttons('Translate again')).toHaveLength(0)
    expect(text()).toContain('Russian')
  })

  it('should keep translations of languages which are not configured', () => {
    open({ ...DONE, enabled: false, languages: [], language: 'ru' })
    expect(text()).toContain('Russian')
    expect(buttons('Translate again')).toHaveLength(0)
  })

  it('should stop waiting after an error or when closed', () => {
    open({ ...STATE, active: ['ru'] })
    documentService.getTranslations.mockReturnValue(
      throwError(() => new Error('offline'))
    )
    jest.advanceTimersByTime(20000)
    expect(documentService.getTranslations).toHaveBeenCalledTimes(2)
    expect(component.state().active).toEqual([])

    open({ ...STATE, active: ['ru'] })
    fixture.destroy()
    jest.advanceTimersByTime(20000)
    expect(documentService.getTranslations).toHaveBeenCalledTimes(3)
  })
})
