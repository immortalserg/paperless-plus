import { Injectable } from '@angular/core'
import { tap } from 'rxjs'
import { Workflow } from 'src/app/data/workflow'
import { MetadataRule } from 'src/app/data/workflow-action'
import { AbstractPaperlessService } from './abstract-paperless-service'

export interface MetadataPreview {
  matched: boolean
  mappings: {
    rule: string
    target: string
    field_id: number
    value: string
  }[]
}

@Injectable({
  providedIn: 'root',
})
export class WorkflowService extends AbstractPaperlessService<Workflow> {
  constructor() {
    super()
    this.resourceName = 'workflows'
  }

  previewMetadata(content: string, rules: MetadataRule[]) {
    return this.http.post<MetadataPreview>(
      this.getResourceUrl(null, 'metadata-preview'),
      { content, rules }
    )
  }

  public reload() {
    this._loading = true
    this.listAll().subscribe((r) => {
      this.workflows = r.results
      this._loading = false
    })
  }

  private workflows: Workflow[] = []

  public get allWorkflows(): Workflow[] {
    return this.workflows
  }

  create(o: Workflow) {
    return super.create(o).pipe(tap(() => this.reload()))
  }

  update(o: Workflow) {
    return super.update(o).pipe(tap(() => this.reload()))
  }

  delete(o: Workflow) {
    return super.delete(o).pipe(tap(() => this.reload()))
  }
}
