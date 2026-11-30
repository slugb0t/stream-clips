export const serviceHelp = {
  monitor: { label: 'Stream monitoring', unit: 'clips-monitor', purpose: 'Checks which watched streamers are live and assigns recording slots.' },
  chat: { label: 'Chat signals', unit: 'clips-chat', purpose: 'Listens for chat reactions that can become clip candidates.' },
  worker: { label: 'Clip processing', unit: 'clips-worker', purpose: 'Extracts, transcribes, and renders your clips.' },
  posts: { label: 'Post preparation', unit: 'clips-posts', purpose: 'Prepares captions, posting plans, and configured publishing jobs.' }
} as const
export type HealthIssue = keyof typeof serviceHelp | 'storage'
export function isServiceIssue(value: string): value is keyof typeof serviceHelp {
  return Object.prototype.hasOwnProperty.call(serviceHelp, value)
}
