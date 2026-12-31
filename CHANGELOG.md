# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Checks on every pull request and push to `main`: the Python unit tests, and the review site's install, tests, typecheck and build. Dependabot keeps the workflow's actions up to date.
- A check of our calls into MediaPipe and faster-whisper, run with the real packages on CPU when their pins or the code that uses them changes. It found that MediaPipe also needs `libgl1`, now listed with the other system packages.
- Use a shared llama.cpp server: `[llm]` now takes an API key file, a fixed slot, sampling settings and a vision switch, and drafts wait while the server is busy unless a post is due soon. Each answer's speed goes to `llm.log` as one JSON line.
- Several model servers instead of one: list them in clips.toml, add them on the Settings page or with `clips model`. Clips uses the first one that is running and can do the job, or only the one you choose. Work that needs images waits for a model that can see.
- A switch between two models in Proxmox containers that share a GPU, on the Settings page and as `clips model switch`. It stops one before it starts the other, and the Settings page shows each step while it runs. Choosing a model there that is off also starts it. Clips never switches by itself.
- A nudity check before an auto-picked clip goes out by itself: the caption model looks at two frames for every second of the finished clip. Frames that look suspicious get a second look, larger and one by one. If it finds nudity, is not sure or cannot check, the clip is held for you and the next best one is checked. It needs a caption model with vision; `[safety] enabled = false` turns it off. It lowers the risk but does not catch everything.

### Changed

- When the model has no vision (`llm.vision = false`), captions are drafted without the thumbnail, layout checks keep the last layout, and screenshot reads ask for the numbers to be typed, instead of sending images the model cannot read.
- With a shared server set, a server that is down, loading or slow to answer, or a rejected API key, keeps clips waiting for their drafts instead of marking them failed. A local llama-server is never started in its place.
- Review site dependencies updated: Nuxt 4.7.1, Nuxt UI 4.13.3, VueUse 15.1.0, Lucide icons 1.2.168 and Vitest 5.1.2. TypeScript stays on 6 until vue-tsc supports 7.
- Python packages updated: ctranslate2 4.9.4 and MediaPipe 1.5.0.
- Review site patch updates: Vue 3.5.48, vue-tsc 3.4.3, and the Inter 5.3.2 and Montserrat 5.3.1 fonts.

### Security

- Web build tools: cross-spawn 7.1.2 and node-forge 1.4.5, for published security advisories.
- Web build tools: tar 8.1.10 and minimatch 11.0.19, for published security advisories. Nuxt's server file tracer still asks for tar 7 and minimatch 10, so pnpm overrides lift them until it catches up.

## [0.1.0] - 2026-12-18

### Added

- A separate VitePress documentation repository with user, operations, and developer guides, local search, and a shorter app README.
- A visual documentation homepage with illustrative clips, caption style previews, and app walkthrough GIFs using fictional sample data.
- Master and per-stage automation controls in Settings, plus an editable daily posting goal that can be switched off.
- A command-center automation overview and the shared posting-goal editor in a modal on Today.
- Visual Scout score breakdowns using the actual configured weights and per-streamer point contributions.
- Editable advanced server settings with validation, a change preview, conflict detection, and restoration to file values.
- Platform setup guides for Instagram, Facebook, YouTube Shorts, and TikTok, including limitations and supported alternatives.
- Temporary 2x playback by holding 2 or pressing and holding the playing video in clip details, Feed, and the editor.
- Recording that follows each streamer's verified Twitch categories, with per-channel chat spike detection over one EventSub WebSocket, and captioned 1080x1920 portrait renders on the GPU.
- Captions from local speech recognition (faster-whisper), with gamer, highlight, bounce and classic styles, a profanity mask, and a speaker check that keeps only the streamer's speech.
- Webcam layouts, measured from the live recording by the local model, with a face check before each clip uses them.
- Post desk: caption and hashtag drafts from a local language model, a daily shortlist, auto-picks and a posting plan with time slots.
- A mobile-first review site built with Nuxt UI: review, ratings and tags, a full screen feed, a settings page, readable events, and reports in a side pane.
- A clip editor with a timeline, trim handles, split and delete.
- Results: how posted clips did, fed back into clip budgets, ranking and posting slots.
- A Get started guide in Settings for a new install: log in to Twitch with your own developer app first, then add the first streamers. An empty Streamers page says what to do next.
- Logging in to Twitch from the review site: paste the app's Client ID, click Log in with Twitch and approve the code on Twitch, with no config edit, restart or terminal command. The token keeps the Client ID it was issued to, and every Twitch call uses it.
- Find streamers: suggestions from live samples and Twitch clips in several categories, and adding or removing streamers with their categories on the site.
- Daily Twitch top clips from the watched streamers, made into clips.
- Instagram and Facebook Reels publishing, off by default, with numbers read back from Meta.
- Posting the day's picks by themselves while away, at a time set for each clip.
- Retries for failed posts, and Discord messages through a channel webhook when a post stops.
- A tighter-cut experiment (`clip.cut_mode` off, shadow or on) and a read-only replay of it over past clips.
- Clean-up of held-back, rejected and raw video, with quotas for raw and derived files.
- Deploy, install and roll-back scripts, and systemd units for every service.
- License, citation files (`CITATION.cff`, `codemeta.json`), a contributing guide, a code of conduct, a security policy, and issue and pull request templates.

### Changed

- Today focuses on health, recording, posting stats, and seven-day post performance. Connections, setup, and automation controls are grouped in Settings.
- Fresh Streamers and Posts pages guide users through setup before offering unavailable actions or empty statistics.
- Fresh-state health checks explain missing setup and service issues with a next action for each.
- Pilot review, missed-moment audits, and reports move out of normal navigation into advanced maintenance diagnostics. Everyday feedback remains in Posts.
- Posts shares Grid and Feed views across screen sizes, with remembered preferences and matching filters.
- Results leads with what works and visual platform analytics, followed by sortable, filterable clip results.
- Status provides event filters with removable badges and recovery guidance for failed health checks.
- Actions taken on the review site are recorded as `owner`.
- The example config starts with no streamers: pick them on the review site's Streamers page, or list a first watch list under `[[channels]]`.
- Nothing assumes Grand Theft Auto VI any more: the default category is `twitch.category_name` (Just Chatting when unset), and hashtags and prompts follow it. The report column `live_gta6_category_s` is now `live_category_s`.

### Fixed

- Scout category artwork and captions align consistently across rows, including categories without artwork.
- Instagram uploads stay under the size and time limits Instagram accepts, and a timed-out upload is sent again to the same container.
- Clips without speech no longer fail in the speaker filter.
- A clip is tried again when the caption model crashes.
- Shouting and screaming in captions, and picking caption options, including quoted ones.
- iPhone zoom no longer sticks on the review site.

[Unreleased]: https://github.com/slugb0t/stream-clips/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/slugb0t/stream-clips/releases/tag/v0.1.0
