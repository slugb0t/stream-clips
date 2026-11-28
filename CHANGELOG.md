# Changelog

All notable changes to this project are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Recording that follows each streamer's verified Twitch categories, with per-channel chat spike detection over one EventSub WebSocket, and captioned 1080x1920 portrait renders on the GPU.
- Captions from local speech recognition (faster-whisper), with gamer, highlight, bounce and classic styles, a profanity mask, and a speaker check that keeps only the streamer's speech.
- Webcam layouts, measured from the live recording by the local model, with a face check before each clip uses them.
- Post desk: caption and hashtag drafts from a local language model, a daily shortlist, auto-picks and a posting plan with time slots.
- A mobile-first review site built with Nuxt UI: review, ratings and tags, a full screen feed, a settings page, readable events, and reports in a side pane.
- A clip editor with a timeline, trim handles, split and delete.
- Results: how posted clips did, fed back into clip budgets, ranking and posting slots.
- A Get started guide on the review site's Today page for a new install: log in to Twitch with your own developer app first, then add the first streamers. An empty Streamers page says what to do next.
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

- Actions taken on the review site are recorded as `owner`.
- The example config starts with no streamers: pick them on the review site's Streamers page, or list a first watch list under `[[channels]]`.
- Nothing assumes Grand Theft Auto VI any more: the default category is `twitch.category_name` (Just Chatting when unset), and hashtags and prompts follow it. The report column `live_gta6_category_s` is now `live_category_s`.

### Fixed

- Instagram uploads stay under the size and time limits Instagram accepts, and a timed-out upload is sent again to the same container.
- Clips without speech no longer fail in the speaker filter.
- A clip is tried again when the caption model crashes.
- Shouting and screaming in captions, and picking caption options, including quoted ones.
- iPhone zoom no longer sticks on the review site.

[Unreleased]: https://github.com/slugb0t/stream-clips/commits/main
