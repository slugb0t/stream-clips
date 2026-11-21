import type { PostFilters } from '~/utils/types'
import { DEFAULT_FILTERS } from '~/utils/text'

const KEY = 'clips.postFilters'

/** The Posts list filters this browser last used (Previous / Next on a clip follow them). */
export function savedFilters(): PostFilters {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '{}') as Partial<PostFilters>
    return { ...DEFAULT_FILTERS, ...raw }
  } catch {
    return { ...DEFAULT_FILTERS }
  }
}

export function saveFilters(f: PostFilters): void {
  try {
    localStorage.setItem(KEY, JSON.stringify({ status: f.status, channel: f.channel, sort: f.sort }))
  } catch {
    // private mode or storage blocked: filters just are not remembered
  }
}
