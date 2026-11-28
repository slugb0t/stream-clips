<script setup lang="ts">
import type { Setup } from '~/utils/types'
import { inline } from '~/utils/markdown'

// The first steps of a new install, shown on Today until they are done. Step 1 is the owner's own
// Twitch developer app and its login, since every Twitch check (live status, chat, adding a
// streamer) runs on it. Step 2 is the first streamers.
const props = defineProps<{ setup: Setup }>()

const RESTART = 'systemctl restart clips-monitor clips-chat clips-worker clips-web clips-posts'
const twitchDone = computed(() => props.setup.app && props.setup.login)
const streamersDone = computed(() => props.setup.streamers > 0)
const doneCount = computed(() => Number(twitchDone.value) + Number(streamersDone.value))
</script>

<template>
  <section class="overflow-hidden rounded-xl border border-primary/40 bg-primary/5">
    <div class="flex items-center gap-2 border-b border-primary/20 px-4 py-3">
      <UIcon name="i-lucide-list-checks" class="size-4 text-primary" />
      <h2 class="flex-1 font-display text-sm font-bold tracking-wide uppercase">
        Get started
      </h2>
      <span class="text-xs text-muted">{{ doneCount }} of 2 done</span>
    </div>

    <ol class="divide-y divide-primary/15">
      <li class="flex gap-3 p-4">
        <span
          class="grid size-7 flex-none place-items-center rounded-full font-display text-sm font-extrabold"
          :class="twitchDone ? 'bg-success/15 text-success' : 'bg-primary text-inverted'"
        >
          <UIcon v-if="twitchDone" name="i-lucide-check" class="size-4" />
          <template v-else>1</template>
        </span>
        <div class="min-w-0 flex-1 space-y-3">
          <div>
            <p class="font-semibold">
              Log in to Twitch with your own app
            </p>
            <p class="text-sm text-muted">
              <template v-if="twitchDone">
                Done: the recorder is logged in to Twitch.
              </template>
              <template v-else>
                Every Twitch check (who is live, chat, adding a streamer) runs on your own Twitch developer app and your Twitch login.
              </template>
            </p>
          </div>

          <ol v-if="!twitchDone" class="space-y-4 text-sm">
            <li class="flex gap-2.5">
              <UIcon :name="setup.app ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="mt-0.5 size-4 flex-none" :class="setup.app ? 'text-success' : 'text-dimmed'" />
              <div class="min-w-0 flex-1 space-y-2">
                <p>
                  <b>Register an app</b> in the Twitch developer console: Client Type <b>Public</b>, OAuth Redirect URL
                  <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">https://localhost</code>
                  (the form needs one; it is not used). Copy its <b>Client ID</b>.
                </p>
                <UButton
                  v-if="!setup.app"
                  to="https://dev.twitch.tv/console/apps"
                  target="_blank"
                  label="Open the Twitch console"
                  trailing-icon="i-lucide-external-link"
                  color="neutral"
                  variant="outline"
                  size="sm"
                />
              </div>
            </li>
            <li class="flex gap-2.5">
              <UIcon :name="setup.app ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="mt-0.5 size-4 flex-none" :class="setup.app ? 'text-success' : 'text-dimmed'" />
              <div class="min-w-0 flex-1 space-y-2">
                <p>
                  <b>Put the Client ID in the config</b>: in
                  <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">{{ setup.config_path }}</code>, under
                  <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">[twitch]</code>, set
                  <code class="rounded bg-elevated px-1 py-0.5 font-mono text-[0.85em]">client_id = "your Client ID"</code>.
                  <template v-if="!setup.app">
                    Then restart the services:
                  </template>
                </p>
                <CommandLine v-if="!setup.app" :command="RESTART" />
              </div>
            </li>
            <li class="flex gap-2.5">
              <UIcon :name="setup.login ? 'i-lucide-circle-check' : 'i-lucide-circle'" class="mt-0.5 size-4 flex-none" :class="setup.login ? 'text-success' : 'text-dimmed'" />
              <div class="min-w-0 flex-1 space-y-2">
                <p><b>Log in</b> on the server:</p>
                <CommandLine command="clips auth login" />
                <p class="text-muted">
                  It prints a code. Open <b>twitch.tv/activate</b>, enter the code and approve. This step turns green within a minute.
                </p>
                <p v-if="setup.login_error" class="text-xs text-muted">
                  Last check: <MarkdownInline :parts="inline(setup.login_error)" />
                </p>
              </div>
            </li>
          </ol>
        </div>
      </li>

      <li class="flex gap-3 p-4">
        <span
          class="grid size-7 flex-none place-items-center rounded-full font-display text-sm font-extrabold"
          :class="streamersDone ? 'bg-success/15 text-success' : twitchDone ? 'bg-primary text-inverted' : 'bg-elevated text-muted'"
        >
          <UIcon v-if="streamersDone" name="i-lucide-check" class="size-4" />
          <template v-else>2</template>
        </span>
        <div class="min-w-0 flex-1 space-y-3">
          <div>
            <p class="font-semibold">
              Add the streamers to clip
            </p>
            <p class="text-sm text-muted">
              <template v-if="streamersDone">
                Done: {{ setup.streamers }} streamer{{ setup.streamers === 1 ? '' : 's' }} watched.
              </template>
              <template v-else>
                Type a Twitch login and pick the categories to record them in, or let Find streamers suggest some.
                <span v-if="!twitchDone">Needs step 1: adding checks the account on Twitch.</span>
              </template>
            </p>
          </div>
          <div v-if="!streamersDone" class="flex flex-wrap gap-2">
            <UButton :to="{ path: '/streamers', query: { add: '1' } }" icon="i-lucide-plus" label="Add a streamer" size="sm" :disabled="!twitchDone" />
            <UButton to="/scout" icon="i-lucide-telescope" label="Find streamers" color="neutral" variant="outline" size="sm" :disabled="!twitchDone" />
          </div>
        </div>
      </li>
    </ol>

    <p class="border-t border-primary/20 px-4 py-3 text-xs text-muted">
      Then, when a streamer goes live in one of their categories, it records and clips show up in <b>Drafts to review</b>.
    </p>
  </section>
</template>
