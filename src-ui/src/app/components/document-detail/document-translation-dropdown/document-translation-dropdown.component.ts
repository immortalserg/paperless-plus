import {
  Component,
  computed,
  effect,
  inject,
  input,
  LOCALE_ID,
  OnDestroy,
  signal,
} from '@angular/core'
import { RouterModule } from '@angular/router'
import { NgbDropdownModule } from '@ng-bootstrap/ng-bootstrap'
import { exhaustMap, Observable, Subscription, takeWhile, timer } from 'rxjs'
import { BootstrapIconComponent } from 'src/app/components/common/bootstrap-icon/bootstrap-icon.component'
import { DocumentTranslations } from 'src/app/data/document'
import {
  PermissionAction,
  PermissionsService,
  PermissionType,
} from 'src/app/services/permissions.service'
import { DocumentService } from 'src/app/services/rest/document.service'
import { ToastService } from 'src/app/services/toast.service'

const POLL_INTERVAL = 3000

@Component({
  selector: 'pngx-document-translation-dropdown',
  templateUrl: './document-translation-dropdown.component.html',
  imports: [NgbDropdownModule, BootstrapIconComponent, RouterModule],
})
export class DocumentTranslationDropdownComponent implements OnDestroy {
  private readonly documentService = inject(DocumentService)
  private readonly permissionsService = inject(PermissionsService)
  private readonly toastService = inject(ToastService)
  private readonly locale = inject(LOCALE_ID)

  readonly documentId = input<number>()
  readonly canTranslate = input(false)

  readonly state = signal<DocumentTranslations | null>(null)
  readonly requesting = signal(false)

  readonly canRequest = computed(
    () =>
      this.canTranslate() &&
      this.permissionsService.currentUserCan(
        PermissionAction.Add,
        PermissionType.Document
      )
  )

  readonly entries = computed(() => {
    const state = this.state()
    const languages = new Set([
      ...state.languages,
      ...state.translations.map((translation) => translation.language),
    ])
    return [...languages].map((language) => ({
      language,
      name: this.languageName(language),
      available: state.languages.includes(language),
      active: state.active.includes(language),
      error: state.errors[language],
      translation: state.translations.find((t) => t.language === language),
    }))
  })

  private request: Subscription
  private polling: Subscription

  constructor() {
    effect(() => {
      const id = this.documentId()
      this.stop()
      this.state.set(null)
      if (id) {
        // Without translations the page works as before, so stay silent
        this.load(this.documentService.getTranslations(id))
      }
    })
  }

  ngOnDestroy(): void {
    this.stop()
  }

  translate(language: string) {
    if (this.requesting()) return
    this.polling?.unsubscribe()
    this.requesting.set(true)
    this.load(
      this.documentService.translate(this.documentId(), language),
      (error) =>
        this.toastService.showError(
          $localize`Error requesting the translation`,
          error
        )
    )
  }

  private load(
    source: Observable<DocumentTranslations>,
    onError: (error: any) => void = () => {}
  ) {
    this.request?.unsubscribe()
    this.request = source.subscribe({
      next: (state) => {
        this.requesting.set(false)
        this.state.set(state)
        if (state.active.length) this.poll()
      },
      error: (error) => {
        this.requesting.set(false)
        onError(error)
      },
    })
  }

  private poll() {
    const id = this.documentId()
    this.polling?.unsubscribe()
    this.polling = timer(POLL_INTERVAL, POLL_INTERVAL)
      .pipe(
        exhaustMap(() => this.documentService.getTranslations(id)),
        takeWhile((state) => state.active.length > 0, true)
      )
      .subscribe({
        next: (state) => this.state.set(state),
        // Shown again when the page is opened next time
        error: () => this.state.update((state) => ({ ...state, active: [] })),
      })
  }

  private stop() {
    this.request?.unsubscribe()
    this.polling?.unsubscribe()
    this.requesting.set(false)
  }

  private languageName(language: string): string {
    try {
      const name = new Intl.DisplayNames([this.locale], {
        type: 'language',
      }).of(language)
      return name.charAt(0).toLocaleUpperCase() + name.slice(1)
    } catch {
      return language
    }
  }
}
