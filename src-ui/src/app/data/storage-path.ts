import { MatchingModel } from './matching-model'

export interface StoragePath extends MatchingModel {
  path?: string
  parent?: number | null
  owner?: number | null
}

/**
 * Names are only unique among siblings, so pickers show the full folder path.
 * Returns copies: the API objects are cached and shared between components.
 */
export function withFolderPaths(folders: StoragePath[]): StoragePath[] {
  const byId = new Map((folders ?? []).map((folder) => [folder.id, folder]))
  return folders?.map((folder) => {
    const names = [folder.name]
    const seen = new Set([folder.id])
    let parent = byId.get(folder.parent)
    while (parent && !seen.has(parent.id)) {
      seen.add(parent.id)
      names.unshift(parent.name)
      parent = byId.get(parent.parent)
    }
    return { ...folder, name: names.join(' / ') }
  })
}
