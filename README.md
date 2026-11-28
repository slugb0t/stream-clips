# stream-clips

Self-hosted pipeline that watches a list of Twitch channels, records only the time they
spend in their verified categories (one default category, `twitch.category_name`,
and more per streamer on the Streamers page), detects chat
activity spikes per channel and turns them into captioned 1080x1920 portrait clips for
manual review. A post desk drafts captions and hashtags for each clip with a local
language model and keeps a daily posting plan. Everything runs locally: no paid APIs,
subscriptions or upload services, and nothing is published unless you turn on
Instagram or Facebook publishing.

Licensed under [MIT](LICENSE). To cite it, see [Citing](#citing).

## How it works

```mermaid
flowchart LR
  M[clips-monitor<br>Helix poll, category gate,<br>slots, token refresh] -->|desired_capture| R[clips-record@login<br>one per channel]
  M --> C[clips-chat<br>one EventSub WebSocket,<br>per-channel detectors]
  R -->|segments + PDT manifest| S[(SQLite state<br>/var/lib/clips)]
  C -->|candidates| S
  S --> W[clips-worker<br>extract, ASR, captions,<br>render, fair queue]
  W --> V[clips-web<br>private review + post desk]
  S --> D[clips-posts<br>local LLM captions,<br>daily picks]
  D --> V
  S --> P[clips-report.timer<br>run reports]
  T[clips-topclips.timer<br>5 Twitch top clips a day] -->|downloaded clips| S
```

- **Timing**: every recorded HLS segment keeps Twitch's `EXT-X-PROGRAM-DATE-TIME`; chat
  uses EventSub message timestamps. Both are Twitch clocks, so alignment does not drift
  with download arrival. Missing spans are stored as explicit gaps (`missed_segments`,
  `ad`, `recorder_restart`, `pdt_jump`, `chat_disconnected`, `chat_restart`).
- **Eligibility**: only each streamer's verified category IDs count. Intervals run from the first to
  the last observation in one category; edges caused by a category change (also between two of
  their categories) are trimmed by
  `boundary_margin_s`. Candidates are clamped to these spans. Stale metadata never
  extends an interval.
- **Detection** (per channel): 10 s windows every 1 s, per-sender cap, median baseline of
  the previous 5 min, trigger at 3x with a unique-chatter floor, onset/peak/end, merge
  within 20 s, raid and gift-bomb flags. Candidate = 25 s before the reaction onset to
  15 s after the peak, mapped from chat time to media time with the measured delivery
  latency. A restarted chat service primes its baselines from the chat archive.
- **Processing**: one shared worker. Snippet extraction (stream copy) runs first so the
  source survives raw retention; then ASR (faster-whisper large-v3-turbo on the GPU),
  speech-aware boundary refinement, captions and an NVENC render (quality-based, with a bitrate
  ceiling per clip so every file stays under `render.max_file_mb`, 95). Round-robin across
  channels; hourly per-channel and global budgets defer (never drop) extra candidates.
- **Shouting and screaming** (`asr.gap_fill*`): Whisper's voice filter drops screams over
  loud gameplay. A second pass transcribes only the gaps the first left, each with about 30 s
  of audio around it, and keeps a line only if it is confident, not a stock Whisper phrase,
  not a repeat of nearby speech, and louder than the streamer's normal talking in the clip
  (game characters and background talk are quieter). On recent clips it added about 2% words.
- **Webcam layout** (`layout.*`): clips-posts asks the caption model's vision where the
  streamer's webcam is on 3 live frames at every stream and recording start, every 30
  minutes while recording, and on request (majority kind, median box, in the model's
  0 to 1000 coordinates). A webcam goes on top of the clip in a band shaped like the cam; an
  avatar, camera-only or no-cam stream gets the whole-stream layout. Each clip checks 6 of
  its own frames for a face inside the box first: no face (the layout changed mid-stream,
  or the streamer left) means the whole-stream layout and a new measurement. When a new
  measurement differs, the stream's undecided clips from the last 6 hours render again.
  Boxes under `[render.channels.*]` are only used until the first measurement.
- **Twitch top clips** (`topclips.*`, `clips-topclips.timer`): once a day after 08:00, every
  watched streamer's Twitch clips of the past 24 hours in their categories are ranked together by views
  (several clips of the same moment count as one), ranks 50 to 100 form the pool, and 5 are
  picked at random (at most 2 per streamer; skipping moments already used, moments our own
  recordings already clipped, and clips under 10 s). They are downloaded with streamlink and
  go through the worker like recorded clips. They are not part of a pilot run, do not use a
  streamer's hourly budget or change their taste factor, and rank on Posts like a 4x chat
  spike. `clips topclips --dry-run` shows what would be picked now.
- **Measurement**: a run (`clips run start --days 7`) freezes the config hash and code
  revision and produces daily and final reports, including a random "miss check" sample
  of non-spike windows to estimate what the detector misses.

## Captions

Captions are animated word by word (`render.caption_style`, per channel under
`render.channels.<login>`), with the channel name on a badge:

| Style | Look |
|---|---|
| `gamer` (default) | Montserrat Black capitals with thick outlines on a purple box; the current word turns green and pops |
| `highlight` | Montserrat ExtraBold on a dark rounded box; the current word sits on a yellow box and pops |
| `bounce` | Montserrat Black capitals on a dark box; the current word turns yellow and jumps up while spoken |
| `classic` | The original plain white captions |

Stream audio mixes the streamer's microphone with game audio, so the transcript also
contains game dialogue. Captions keep only the streamer's speech (`[speaker]`, see
`streamclips/speaker.py`):

1. **Game subtitles**: speech whose words appear in the same order in the game's own
   on-screen subtitle (OCR of the subtitle strip, `speaker.game_subtitle_box`, from half a
   second before to half a second after the speech) is game dialogue. Spelling variants,
   fillers and misheard longer words are tolerated; common words alone ("are you") do not
   count. A 3+ word stretch of subtitle inside otherwise kept speech is cut out.
2. **Lip motion**: when the clip shows a webcam (measured, see Webcam layout), speech heard while the streamer's lips do
   not move is not the streamer. Lip motion is measured relative to the same clip's quiet
   moments (mouth opening and the whole lip outline), so framing and tracker jitter cancel
   out and subtle talking still counts. The threshold is learned per channel from the lip
   motion seen during subtitle-confirmed game lines, because some streamers keep reacting
   while game characters talk.
3. Speech with no evidence either way is kept.

Each clip gets `speaker.json` with every decision and its evidence. `speaker.mode = "shadow"`
decides and logs but keeps every word. Speaker voiceprints were tested and dropped: on
compressed stream audio over a game soundtrack they did not separate the streamer from game
characters reliably.

Caption text is cleaned before display (`streamclips/caption_text.py`); `transcript.json`
keeps the raw recognition:

- Profanity is masked to its first letter plus asterisks ("s***"). Mild words such as "damn"
  and "hell" are left alone; `render.censor_words` adds more, `render.censor = false` turns
  masking off.
- Gamer lingo that speech recognition hears as names is fixed ("Gigi's" becomes "GGs");
  `render.caption_fixes` adds more. Prompting Whisper with the lingo was tested and rejected:
  it fixed the word but silently dropped other speech.

The font in `assets/fonts` is Montserrat (SIL Open Font License 1.1, licence file next to it).

## Post desk

`clips-posts` drafts the text that goes under each clip on TikTok or Instagram Reels, and
the review site turns approved drafts into a daily posting plan. TikTok posts are made by
hand from the plan (copy the text, share or download the video); Instagram and Facebook Reels
can be published by the app (see [Instagram and Facebook publishing](#instagram-and-facebook-publishing)),
off by default.

- **Drafts**: for every ready clip from the last `posts.lookback_h` hours (newest first) a
  local model gets the streamer's own words (the burned-in captions), everything else heard,
  the chat around the spike and the clip's still frame, and returns `posts.options` caption
  options, up to `posts.extra_tags` hashtags from `posts.hashtag_pool`, and a 1 to 10 rating
  of how likely a stranger keeps watching. Captions are masked with the same profanity rules
  as the video, links, tags and mentions are removed, and long dashes become commas.
- **Hashtags**: `posts.fixed_tags` (empty: the category's own, such as `#JustChatting`), then the streamer (`#<login>`, or
  `posts.channel_tags`), then the model's picks, at most `posts.max_tags`. The credit line
  (`posts.credit`) names the channel.
- **Score**: 65% model rating, 35% chat spike (`2.5 * log2(ratio)`, capped at 10), plus 1.5
  if the clip was accepted in review (minus 3 if rejected).
- **Shortlist**: only the best `posts.shortlist_per_day` clips of each day (by score) wait for
  review, at most `posts.shortlist_per_streamer` per streamer and one per moment (clips of the
  same stream closer than `posts.shortlist_moment_s`). Clips already decided keep their place,
  so a decision does not pull in the next clip. The other drafts are held back: they have their
  own tab, can still be approved, and are cleaned up like any unreviewed clip. `0` turns it off.
- **Feedback**: edits made before approving, and notes ("less cringe", "never say bro"),
  are stored in `post_feedback`; the newest style notes and edits go into every request, so
  the drafts follow the owner's taste. "New options with this note" redrafts one clip.
- **Plan**: approving takes the next free slot in `posts.slots` (2 to 4 a day). If fewer
  than `posts.min_per_day` posts are planned for the day by `posts.autopick_at`, the best
  drafts are auto-picked, one per streamer first.
- **Done**: after posting by hand, "Done" (clip page or Queue, one or several at once) marks
  the post as posted, takes it off the Queue and deletes its video files right away.
- **Feedback**: every clip page on Posts has one set of decision buttons for its status
  (to review: Approve, Save, Reject; approved: Save, Reject, Back to drafts; posted: Save;
  rejected: Approve, Save; no draft yet: Draft now, Reject) and optional good and bad tags
  (`taste.TAGS_GOOD`, `taste.TAGS_BAD`: funny, great reaction, needs context, setup missing,
  drags on and so on) with a note. Approve and Reject save the ticked tags; on an already
  decided clip, Save does. Pilot review rates with Good clip, Not sure or Bad clip and the same
  tags. Both store tags in `reviews` (column `page`); only Pilot review ratings keep a clip
  from clean-up.
- **Taste**: every judged clip counts once, as good or bad, by its latest judgment: approve,
  Done or posted, or reject on Posts, Good clip or Bad clip on Pilot review (Not sure only adds
  tags). That
  gives each streamer a weight, `(good + 2) / (good + bad + 4)`, and a factor (weight / 0.5,
  limited to `taste.min_factor` to `taste.max_factor`). The factor scales that streamer's clip
  budget (`budget.per_channel_per_hour`), decides whether their over-budget clips are rendered
  later when the GPU is idle (`taste.backfill_min_factor`), and divides their recorded time
  when streamers wait for a recording slot. Drafts rank with `taste.score_bonus * (weight -
  0.5)`, and the caption model sees the most used tags and the newest good and bad clips with
  their tags and notes when it rates new ones. Timing tags are counted only; they do not move
  cut points. `clips taste` prints the table and the tag counts.
- **Filters**: the Posts and Pilot review filters are remembered per browser (local storage
  in the app, a cookie on the classic pages).
  Approve, Reject and Done move on to the next clip in the filtered, sorted list; the clip page
  shows
  Previous and Next within it.
- **Model**: llama.cpp's `llama-server` with Qwen3.8-27B (Q4_K_M GGUF plus the vision
  projector, Apache 2.0), about 17.5 GB of GPU memory next to the 1.5 GB speech model. The
  service starts the server on a free localhost port when it has work, checks free GPU
  memory first (`llm.min_free_vram_gb`), and stops it after `llm.idle_unload_s` idle. llama-server's
  own host-RAM prompt cache stays off (`llm.cache_ram_mb`, `llm.ctx_checkpoints`): it grows with
  every request and stalls the server inside the service's memory limit. Set `llm.url` to use a
  shared OpenAI-compatible server instead.

### Editing a clip

**Edit video** on the clip page opens the editor (`/edit/<id>`), so the video the app holds is
the one that gets posted, and Results and steering use the posted length:

- **Trim** the start and end, **Cut** out dead parts (up to 11), fix misheard words in the
  **Captions** (a line keeps its word timing when the word count stays; new words get the
  channel's lingo fixes and profanity masking), and switch the **Layout** between webcam on top
  and the whole stream (rendered again from the source snippet, which clean-up keeps for
  approved and auto-picked posts until Done; no new speech recognition).
- The preview skips the removed parts; keys on a computer: Space, I/O (start/end), C (cut),
  arrows (0.1 s, with Shift 1 s).
- **Save** queues the edit; the worker renders it before new clips (about half a minute, a
  minute and a half with a layout switch) with the same size ceiling as new clips. Every edit
  starts from the clip as first rendered (kept as `portrait.orig.mp4` and friends), so
  changing or **Undo edits** loses nothing. The captioned and caption-free videos, captions,
  thumbnail (at the chat peak) and `evidence.json` follow the edit; `candidates.edited_dur` is
  the new length.
- Edits wait while the clip is being published, and publishing waits for an edit that is
  rendering. A post already on a platform keeps its video there. Rendering the clip again
  from scratch (a layout re-check, `clips rerender`) drops the edit; clips with an edit are not
  re-checked by the layout reconcile.

## Results

How posted clips did, entered on the site, steers what gets clipped (`analytics.py`).

- **Platforms**: `posts.platforms` (TikTok, Instagram, Facebook Reels, YouTube Shorts) on
  each clip's Posting section and Results.
- **Entering numbers**: a posted clip's page has **How it did**, with **Add numbers**: pick
  screenshots of the post or its insights page (one per platform) and the caption model in
  `clips-posts` reads views, likes, comments, shares, reposts, saves and, when shown,
  average watch time and the share watched to the end. Check them, fix any (`12.3K` and
  `1,234` work), set the posted date, save. Numbers can also be typed. Screenshots are scaled
  to a JPEG in the browser (at most `analytics.max_upload_mb`), stored in the clip's folder
  (`stats/`) and never leave the server. Every save is a snapshot (`post_stats`); add newer
  numbers as views grow.
- **Settled numbers**: a snapshot counts once it was read `taste.audience_min_age_h` (48)
  after posting. Posted clips between `analytics.due_after_h` (3 days) and
  `analytics.due_window_days` old without settled numbers are listed as "Add how it did"
  (Today, Results).
- **Result per clip**: on each platform, a percentile among the past
  `taste.audience_window_days` of clips there: views (`taste.audience_views_weight`, 0.7) and
  engagement, (likes + comments + shares + reposts + saves) / views. A clip's result is the
  mean over its platforms; a platform with one clip does not count yet.
- **Steering**: once `taste.audience_min_clips` (10) clips have settled numbers, each
  streamer's taste weight becomes `(1 - s) * owner weight + s * viewers' weight`, with
  `s = taste.audience_share * n / (n + taste.audience_prior)` for a streamer with `n` such
  clips (the viewers' weight is their results shrunk to 0.5 with the same prior). That moves
  their clip budget, recording time and ranking. Twitch top clips do not move a streamer. The
  caption model also sees the `posts.audience_examples` posted clips that did best and
  worst, with their captions and views.
- **Results page** (`/results`): views per platform and where clips got the most views,
  typical views by streamer, category, your tags, length, chat reaction and posting time
  (against all clips with settled numbers; fewer than 3 clips is too few to tell), the best
  and worst clips, and the list still waiting for numbers. The Queue shows where a streamer's
  clips do best once two platforms have two settled clips each.
- **Numbers from Meta** (`metastats.py`): once Instagram is connected (`clips ig login`),
  `clips-posts` reads the numbers of clips on Instagram and Facebook by itself,
  `analytics.meta_read_days` after posting (1, 3, 7, then weekly to 28 days), one read at a
  time. Clips the app published are known by id; clips posted there by hand need their link
  on the post (an Instagram link is matched through the account's recent posts). Each read
  is a snapshot like typed numbers (`source = api`). "Add how it did" then only lists clips
  posted by hand elsewhere (TikTok); Results shows which platforms come in by themselves.
- **Watch time**: where a platform gives the average watch time, how much of the clip
  viewers watched (as a percentile on that platform) counts `taste.audience_hold_weight`
  (0.2) of a clip's result, taken out of the views weight. Results shows it as "watched 62%".
- **Clip traits**: once `analytics.trait_min_clips` (20) clips have settled numbers, a draft's
  ranking score is multiplied by how clips with its category, length and chat reaction do
  (typical views of the group against all, to the power 0.25, groups of at least
  `analytics.trait_min_group` clips, capped at `analytics.trait_max_lift`, +/- 15%). The clip
  page's "Why this clip" says which traits moved it.

## Find streamers

`clips-scout.timer` (`scout.py`) suggests streamers to watch on the site's **Find streamers**
page (`/scout`, also from the Streamers page and the More menu). Suggestions only: nothing is
added without the Add button.

- **Every 10 minutes**: the top `scout.top_n` (300) live English streams of each scouted
  category (`scout.categories`, default: the main category) and whether a recorder was free
  (fewer than `capture.max_recordings` busy).
- **Once a day** after `scout.daily_at`: the past day's Twitch clips of the
  `scout.clip_candidates` streamers seen longest, plus the watched ones. The first run also
  takes the category's clips of the past 7 days, so suggestions show on day one.
- **Score** (0 to 100, against everyone seen with at least `scout.min_hours` hours, watched
  streamers included): clip moments per hour (several clips of one moment count once, at
  least `scout.min_clip_views` views), hours streamed, the share of their live time when a
  recorder was free, and typical viewers (`scout.w_*`). Before a full day is sampled the
  score uses clip moments and viewers only ("Early look").
- **Cards**: why in words, the best clip, Live now, Add (the Add drawer, filled in),
  Twitch, and Not for me (hidden, with undo). "Your streamers" shows the same score for the
  watch list, with a note when one was quiet this week or many suggestions score higher.
- About 3 Twitch calls every 10 minutes and about 70 a day. Samples older than
  `scout.keep_days` (14) are deleted.

## Review site

`clips-web` serves a mobile-first app (Nuxt 4 with Nuxt UI, in `web/`) and the JSON API it
uses, behind the same Basic auth and same-origin check on writes. On a phone it has a bottom
tab bar (Today, Posts, Queue, Streamers, More); on a wide screen a sidebar. Clip pages keep
their decision buttons at the bottom of the screen, swipe left or right for the next or
previous clip, and take keys on a keyboard (A approve, R reject, S save, J next, K previous;
U "not sure" on the pilot's clip review). Dark by default, with a light mode.

| Page | What |
|---|---|
| `/` | Today: the day's posting plan against its target, drafts waiting, who records, service health and warnings |
| `/posts` | Getting clips posted: the day's shortlist to review, held-back drafts and every other status; filter by streamer, sort by score, chat spike, chatters, model rating, newest or shortest |
| `/p/<clip>` | Player, why the clip was made, caption options (picking one fills the caption), edit caption and hashtags, good and bad tags, approve, reject, redraft with a note, mark posted, Done |
| `/queue` | Approved posts not yet Done, with the full post text, copy, share, download and Done (one or ticked) |
| `/results` | How posted clips did: per platform, what kinds of clips do well, best and worst, what still needs its numbers |
| `/streamers` | The watch list: Add (checks the Twitch account, pick categories), each streamer's categories, Remove (shows what gets deleted first). Who records, who waits for a slot; per streamer Auto, Favorite or Never, "Record instead of" a recording streamer, "Stop for this stream", and the taste effect. Each category's name in captions and hashtag |
| `/status` | Pilot run, heartbeats, channels, candidates in the last 24 hours, disk and recent events |
| `/review`, `/c/<clip>` | Pilot review: the pilot's daily random review set and all candidates, rated with the same verdicts and tags |
| `/eval`, `/e/<window>` | The pilot's missed-moment check |
| `/reports` | Pilot reports |
| `/classic/...` | The older server-rendered pages (same paths under `/classic`), kept for a while |

The API (JSON; writes are `POST` with a JSON object body):

| Endpoint | What |
|---|---|
| `GET /api/today`, `GET /api/status` | Home screen and status |
| `GET /api/posts`, `GET /api/posts/<clip>`, `GET /api/feedback` | Posts list (`status`, `channel`, `sort`, `offset`, `limit`), one clip with its place in the list, caption feedback |
| `POST /api/posts/<clip>` | `{"action": "approve" \| "reject" \| "save" \| "unplan" \| "done" \| "regen" \| "feedback" \| "draft_now" \| "posted" \| "stats" \| "ig_publish", ...}`; with `filters` the reply names the `next` clip |
| `POST /api/posts/<clip>/stats`, `POST /api/posts/<clip>/stats/read` | `{"action": "save", "entries": [{"platform", "views", "likes", ..., "posted_day", "read_id"}]}` or `{"action": "delete", "id"}`; a screenshot as `{"image": "data:image/jpeg;base64,..."}` for the caption model to read (the clip page polls `GET /api/posts/<clip>`) |
| `GET /api/results?days=7\|30\|all&platform=` | The Results page |
| `GET /api/queue`, `POST /api/queue/done` | The posting plan; Done for several clips (`{"ids": [...]}`) |
| `GET /api/streamers`, `POST /api/streamers` | Streamer rows, streamers being removed, categories in use; `{"action": "mode" \| "swap" \| "skip" \| "record_now" \| "clear" \| "measure" \| "add" \| "remove" \| "categories", "login": ..., "categories": [{"id": ...}]}` |
| `GET /api/streamers/<login>/removal` | What removing them deletes (clips, open posts, GB) |
| `GET /api/twitch/user?login=`, `GET /api/twitch/categories?q=` | Account check and category search on Twitch, for adding a streamer |
| `POST /api/categories/<id>` | `{"short", "tag"}`: a category's name in captions and its hashtag |
| `GET /api/review`, `GET /api/candidates/<clip>`, `POST /api/candidates/<clip>/review`, `POST /api/candidates/<clip>/story` | Pilot review and ratings |
| `GET /api/eval`, `GET /api/eval/<window>`, `POST /api/eval/<window>/review` | Missed-moment check |
| `GET /api/reports` | Report files |

The app is built on the machine that deploys (`deploy/deploy.sh` runs `pnpm install` and
`pnpm generate` in `web/`) and ships as static files in the release's `webui/`, so the
service host needs no Node. Fonts and icons are bundled at build time; the app loads nothing
from outside. Without a `webui/` folder (a Python-only checkout) `/` shows the classic pages.

## Recording choices and clip clean-up

- **Watch list** (`watch.py`): lives in the database (`channels.enabled`); `[[channels]]` in the
  config only seeds it on the first start. **Add** on the Streamers page checks the account on
  Twitch and saves its Twitch id; the streamer goes last in the priority order and is
  recorded in the default category unless others are picked (Twitch category search). Each
  clip remembers its category (`candidates.game_id`): captions say "playing <name in
  captions>" (or "streaming in" for Just Chatting and the like), posts start with the
  category's hashtag, and the hashtag pool is `posts.hashtag_pool` for the default category
  and `posts.other_hashtag_pool` for the rest. **Remove** shows what goes, stops watching at
  once (their clips and open posts leave every list) and the monitor deletes their files
  once nothing of theirs records or renders, as `clips remove-streamer` does. Recorder units
  need root: the site writes `/var/lib/clips/watchlist.stamp`, and `clips-recorders.path`
  runs `deploy/recorders.sh`, which reads the watched logins as the clips user and starts or
  stops `clips-record@<login>` (also every 5 minutes from `clips-recorders.timer`).
- **Streamers page**: Favorite streamers get a recording slot first whenever they are live in their category,
  taking it from an Auto streamer; Never is never recorded. "Record instead of X" and "Stop
  for this stream" last until that stream ends. Otherwise a running recording is never
  stopped for another one. Stored in `channel_prefs`; the monitor applies them on its next
  poll (`twitch.poll_interval_s`). Each streamer also shows where their webcam was last
  measured, with the frame and the box drawn on it, and a **Measure webcam now** button
  while they record.
- **Clean-up** (`cleanup.*`, with retention every 10 minutes) deletes video files only; the
  thumbnail, captions, transcript, chat excerpt and post text stay. Done: at once. Posted by
  the app: after `posted_after_h`. Rejected: after `rejected_after_h` (1 h; learning uses the
  tags, notes and transcript, which stay). Held back from the day's shortlist: after
  `held_after_h` (24 h). Never approved: after `unreviewed_after_h`. The source snippet and re-render backup: after `source_after_h`,
  except for approved and auto-picked posts (the editor can switch their layout until Done). The
  editor's copies go with the videos, and a clip whose edit is rendering is left alone.
  Approved and auto-picked clips keep their videos until Done. A run's daily review set and
  clips rated on Pilot review keep everything until the run ends plus
  `keep_review_set_days`. Webcam measurement frames go after `layout.keep_days`, except
  each streamer's newest. `clips cleanup --dry-run` shows what would go.

## Instagram and Facebook publishing

`clips-posts` can publish planned posts as Instagram Reels and as Facebook Reels on the linked
Page through Meta's official Graph API (Instagram API with Facebook Login, Reels Publishing
API). The video goes straight from this host to Meta's upload endpoint, so nothing on the host
needs a public link. TikTok stays one tap from the Queue: its API only posts publicly for apps
TikTok approves, and driving its website breaks its terms.

- **Needs**: an Instagram professional (creator or business) account linked to a Facebook
  Page, and a Meta developer app of type Business with the Instagram product. The owner's
  own account works with the app in development mode; no App Review.
- **Connect**: in the Graph API Explorer, pick the app, add `instagram_basic`,
  `instagram_content_publish`, `instagram_manage_insights`, `pages_show_list`,
  `pages_read_engagement`, `pages_manage_posts`, `pages_manage_engagement` and
  `read_insights` (`business_management` too if the Page is in a business portfolio), generate a user token
  and allow the Page and the Instagram account. Then run `clips ig login` on the service host
  and paste the app ID, app secret and that token (input is hidden). It swaps them for a
  Page token that does not expire and stores only that and the account IDs in
  `instagram.token_path` (0600). The app secret is not stored. It also lists any permission
  the token is missing. One login serves both platforms; `clips ig status` and
  `clips fb status` check it.
- **Switch on**: `[instagram] enabled = true` and `[facebook] enabled = true`. The post page
  then has "Publish to Instagram now" and "Publish to Facebook now". With
  `auto_publish = "approved"` (or `"all"`, which includes auto-picks) planned posts go out at
  their slot, at least `min_gap_min` apart per platform; posts more than `max_overdue_h` late
  are skipped. Each platform has its own settings (`publish.py` decides what goes out when).
- **Done and automatic posts**: pressing Done (posted on TikTok) before the slot does not stop
  them: `posts.planned_as` remembers whether the post was approved or auto-picked, and
  clean-up keeps the video until every automatic post is out (or too late, or out of tries).
- **Facebook per post**: the same Reels copy as Instagram; `video_reels` start, upload,
  finish with the caption as description, then status is polled and the link stored. Meta
  allows 30 API Reels per Page per day.
- **Per post**: the clip is re-muxed (video copied, AAC audio at `instagram.audio_kbps`, index
  first, no edit list; re-encoded smaller when over `instagram.max_upload_mb`), a REELS container is created with the saved caption and hashtags and
  the chat peak as the cover frame, the file is uploaded (sent again to the same container
  when Instagram answers `ProcessingFailedError`, up to `upload_tries`; when the container then
  refuses the video, a fresh container gets it, up to `containers_per_try`), processing is polled,
  then the reel is published and its link stored with the post.
- **Failures** are shown on the post and the Posts page. A failed automatic post is tried again
  after `retry_after_min` (10, 30, then 60 minutes), up to `max_attempts` tries in all. A publish
  interrupted by a restart, or one that failed after Meta accepted the video, is never retried
  by itself, since it may have gone out.
- **Discord**: with a channel webhook stored, the owner gets a message when a post will not go
  out by itself any more (tries used up, "Publish now" failed, or a restart cut it off), with
  the reason and a link to the post. Create the webhook in the channel's settings
  (Integrations, Webhooks, New Webhook, Copy Webhook URL), then run `clips notify set`
  (input is hidden; stored in `notify.webhook_path`, 0600, never printed) and
  `clips notify test`. `[notify] events` can add `"retry"` (each failed try another follows)
  and `"published"` (each post that went out); `site_url` is the review site address for links.
- **Limits**: Instagram allows a set number of API posts per 24 hours (checked before each
  post); captions up to 2,200 characters and 30 hashtags.

## Requirements

| Need | Notes |
|---|---|
| Linux host or container | Developed on Debian 13 in an unprivileged Proxmox LXC |
| NVIDIA GPU with NVENC and CUDA 12 | ASR and encoding run on the GPU; in a container the user-space libraries must match the host driver |
| ffmpeg 7 with `h264_nvenc` and `libass`, Python 3.13, sqlite3, `libegl1`, `libgles2` | See the header of `requirements.txt` |
| Disk | Raw video is about 3.7 GB per hour per 1080p60 stream; raw retention is capped by `retention.raw_quota_gb` |
| Twitch account and developer app | Public client type, device code flow, scope `user:read:chat` only |
| llama.cpp CUDA build and a GGUF model (post desk only) | `llm.server_bin`, `llm.model`, `llm.mmproj`; about 19 GB of disk and 18 GB of GPU memory while drafting |
| Node 24 and pnpm on the deploying machine | Builds the review site's app (`web/`); not needed on the service host |

## Setup

1. **User and directories** (as root):
   ```sh
   useradd --system --home /var/lib/clips --shell /usr/sbin/nologin clips
   install -d -o root -g clips -m 0750 /etc/clips /etc/clips/secrets
   install -d -o clips -g clips -m 0750 /var/lib/clips /var/cache/clips /srv/clips-media
   install -d -o clips -g clips -m 0700 /var/lib/clips/secrets
   ```
2. **Python environment**: `python3 -m venv /var/cache/clips/venv && /var/cache/clips/venv/bin/pip install -r requirements.txt`
3. **Speech model** (downloaded once, loaded offline afterwards):
   ```sh
   HF_HOME=/var/cache/clips/hf /var/cache/clips/venv/bin/python -c \
     "from huggingface_hub import snapshot_download; print(snapshot_download('mobiuslabsgmbh/faster-whisper-large-v3-turbo'))"
   ```
   Put the printed path in `asr.model`. The face model for the caption speaker check:
   ```sh
   install -d -o clips -g clips /var/cache/clips/models
   curl -fL -o /var/cache/clips/models/face_landmarker.task \
     https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/latest/face_landmarker.task
   ```
4. **Twitch app**: register an application in the Twitch developer console with client
   type **Public** (the form requires an HTTPS redirect URL such as `https://localhost`;
   the device code flow does not use it). Copy the Client ID.
5. **Config**: copy `config/clips.example.toml` to `/etc/clips/clips.toml` (0640
   root:clips) and set the category (`twitch.category_name`), `run.timezone` and
   `web.bind`. `twitch.client_id` is optional: leave it as `REPLACE_ME` to paste the
   Client ID on the review site in step 8 instead.
6. **Review-site password**:
   `openssl rand -base64 18 > /etc/clips/secrets/web_password && chown root:clips /etc/clips/secrets/web_password && chmod 0640 /etc/clips/secrets/web_password`
7. **Install a release**: on Proxmox, copy `deploy/deploy.env.example` to
   `deploy/deploy.env`, fill it in and run `deploy/deploy.sh`. Elsewhere, copy the tree
   to `/opt/clips/releases/<rev>` and run `deploy/install.sh <rev>` as root.
8. **Twitch login**: open the review site. Until this and step 9 are done, its Today page
   lists them under **Get started** and ticks each one off. Paste the Client ID, click
   **Log in with Twitch**, then approve the code on Twitch. The login keeps that Client ID,
   so no restart is needed. In a terminal, `clips auth login` does the same with
   `twitch.client_id` (or the Client ID of the last login).
9. **Pick streamers**: open the review site's **Streamers** page and **Add** the Twitch
   streamers to watch, with their categories. More > **Find streamers** suggests some after
   a day of sampling. (Or list a first watch list under `[[channels]]` before the first start.)
10. **Start a measured run** when the services look healthy: `clips run start --days 7`.

## Security notes

- The review site uses HTTP Basic auth **without TLS**. The default bind is `127.0.0.1`;
  bind it to a private LAN or VPN address, or put a TLS reverse proxy in front. Do not
  expose it to the internet. `web.allow_from` limits which client addresses may connect;
  behind a Tailscale subnet router or `tailscale serve` on another machine, list only that
  machine's address to make the site tailnet-only. Form posts must come from the site
  itself (Origin or Referer check).
- Chat messages and transcripts reach the caption model as material, not instructions;
  its output is cleaned (profanity, links, tags, mentions) before anyone sees it.
- Secrets never go in the config file or in git: the Twitch token is
  `/var/lib/clips/secrets/twitch_token.json` (0600, clips) and the review password is
  `/etc/clips/secrets/web_password` (0640, root:clips).
- The Twitch token only has `user:read:chat`; the app never posts to Twitch. Anyone who
  can open the review site can also redo this login from Today's **Get started** card, which
  only shows while the login is missing or failing.
- Instagram and Facebook publishing are off unless `instagram.enabled` / `facebook.enabled` are set; the Page token is
  `/var/lib/clips/secrets/instagram.json` (0600, clips) and is scrubbed from errors and logs.
  Remove it with `clips ig logout`, or revoke it by removing the app in the Facebook settings.
- Clips contain other people's streams. Get permission before reposting anything.

## Management (on the service host, or prefix with `pct exec <ctid> --` on Proxmox)

| Task | Command |
|---|---|
| Status | `clips status` (or `--json`) |
| Services | `systemctl status 'clips-*'` |
| Logs | `journalctl -u clips-monitor -u clips-chat -u clips-worker -f`, recorder: `journalctl -u clips-record@<login>` |
| Stop everything | `systemctl stop 'clips-*'` |
| Start everything | `systemctl start clips-monitor clips-chat clips-worker clips-web 'clips-record@*' clips-report.timer clips-retention.timer clips-backup-state.timer clips-topclips.timer clips-scout.timer` |
| Twitch login | **Log in with Twitch** on Today while the login is missing; or `clips auth login` (device code), `clips auth status` |
| Measured run | `clips run start --days 7`, `clips run status` |
| Reports | `clips report` (files in `/var/lib/clips/reports/<run>/`); any window: `clips report --last-hours 6` |
| Candidates | `clips candidates --status ready` |
| Story version | `clips story <candidate-id>` |
| Render again | `clips rerender <candidate-id>` (after a layout change; old video kept as `portrait.prev.mp4`) |
| Draft a post now | `clips post-draft <candidate-id> [--note "funnier"]` (starts and stops the model) |
| Post desk logs | `journalctl -u clips-posts -f`; model server output in `/var/log/clips/llm.log` |
| Instagram | `clips ig login`, `clips ig status`, `clips ig publish <candidate-id> --dry-run` (checks everything, posts nothing), `clips ig publish <candidate-id>`, `clips ig logout` |
| Discord messages | `clips notify set` (paste the channel webhook), `clips notify test`, `clips notify status`, `clips notify off` |
| Facebook Reels | `clips fb status`, `clips fb publish <candidate-id> --dry-run` (checks everything, posts nothing), `clips fb publish <candidate-id>` (same login as Instagram) |
| Find streamers | `clips scout --show` (suggestions now), `clips scout --clips` (also fetch the day's Twitch clips now); timer: `systemctl list-timers clips-scout.timer` |
| Detector replay | `clips replay-detect /srv/clips-media/chat/<login>/<stream>.jsonl --set detect.trigger_ratio=2.5` |
| Retention | `clips retention --dry-run` |
| Clip clean-up | `clips cleanup --dry-run` (also runs with retention) |
| Taste per streamer | `clips taste` |
| Webcam per streamer | `clips layout` (latest measurements), `clips layout --measure <login>` (measure again while recording) |
| Add a streamer | Streamers page, Add: checks the Twitch account, pick categories; `clips-recorders.path` starts `clips-record@<login>` within seconds (`journalctl -u clips-recorders`) |
| Stop watching a streamer | Streamers page, the streamer's menu, Remove: stops recording at once, then deletes their clips, raw recording, chat archive and webcam frames, takes their clips off Posts, the queue and the taste signal; database rows stay for history. `clips remove-streamer <login> [--dry-run]` does the same purge for a streamer no longer watched |
| Twitch top clips | `clips topclips --dry-run` (show picks), `clips topclips` (make them now, even if already done today); timer: `systemctl list-timers clips-topclips.timer` |

`pct exec` does not put `/usr/local/bin` on PATH: use `/usr/local/bin/clips` there.

## Deploy, upgrade, roll back

### Tighter-cut experiment

`clip.cut_mode` is `off` by default. `shadow` records a `tight-v1` proposal in each
new detector clip's `meta.json` and `evidence.json` while rendering its baseline.
`on` renders safe proposals. Switching back to `off` restores the old behavior for
future processing; it does not overwrite existing videos or undo manual edits.

The trial keeps about 10 seconds before reaction onset and 8 after its peak, with
a 20 to 40 second target. Intersected ASR segments extend the edges within the
existing five-second refinement allowance. Long reactions, incomplete reaction
coverage and speech needing more context keep the baseline. ASR boundaries do
not establish semantic completeness. Story versions and viewer-made Twitch clips
keep their source cuts. Detection, recording and ranking are unchanged.

The saved `cut` evidence includes baseline/proposed snippet-relative times, mode,
treatment, fallback reason and the rendering configuration hash. Old clips have
no such evidence and are baseline. Compare retention and sharing on consistent
post ages; a shorter duration alone can improve watch percentage. Replay with
`python -m streamclips.replay_cuts --state-db /var/lib/clips/state.db
--run pilot-20261119-0605 --output /tmp/cut-replay.json` from the source tree on a host
with the media mounted. This opens SQLite
read-only, creates only the requested report, and never queues jobs or renders.

`deploy/deploy.sh` builds the review site's app, packages this tree, names it by content hash, unpacks it into
`/opt/clips/releases/<rev>` and switches `/opt/clips/current`. Recorders that are
capturing keep running until `deploy/deploy.sh --restart-recorders`. Roll back with
`bash /opt/clips/releases/<old-rev>/deploy/install.sh <old-rev>` on the service host.

## Files

| What | Where | Back up |
|---|---|---|
| Code releases | `/opt/clips/releases/<rev>`, active `/opt/clips/current` | optional |
| Config | `/etc/clips/clips.toml`, `/etc/clips/clips.env` | yes |
| Secrets | `/var/lib/clips/secrets/twitch_token.json`, `/var/lib/clips/secrets/instagram.json`, `/etc/clips/secrets/web_password` | yes |
| State, ratings | `/var/lib/clips/state.db` (+ `backup/` copies at 01:30) | yes |
| Reports | `/var/lib/clips/reports/<run>/` | yes |
| Raw video, chat, clips | `/srv/clips-media/{raw,chat,candidates,eval}` | no, large and regenerated |
| Post drafts, plan, feedback | `posts` and `post_feedback` tables in `state.db` | yes (with state) |
| venv, models, llama.cpp, scratch | `/var/cache/clips` | no, rebuild from `requirements.txt` and the model links |

## Tests

- `python -m unittest discover -s tests` (or single modules such as `tests.test_instagram`):
  detector, eligibility, admission, gaps, captions, caption styles, the speaker decision
  rules, chat resume, queue fairness, the post desk (caption clean-up, hashtags, score,
  auto-pick, slots, review-site actions), Instagram publishing against a fake Graph API
  (request shapes, failures, restart recovery, scheduling, the token never in errors), and
  the owner controls (favorite, swap, skip and never through the monitor's admission step,
  ratings and tags, taste weights and ranking, clean-up policy and file deletion, Done,
  remembered filters). Tests that need the runtime packages skip without them.
  `tests.test_facebook` covers Facebook Reels and the shared posting rules (Done before the
  slot, keeping the video), `tests.test_metastats` the Meta numbers (schedule, link matching,
  failures), `tests.test_analytics` results, watch time and clip traits, and
  `tests.test_scout` the streamer suggestions.
  `tests.test_api` covers the review site's API and the `/classic` pages.
- `pnpm --dir web test` and `pnpm --dir web typecheck`: the app's text and filter helpers,
  and its types.
- `tests/synthetic_pipeline.py`: end-to-end timing check with a fake live HLS source
  (ads, missing segments, a discontinuity) through the real recorder and worker. Run it
  on the service host; it needs ffmpeg and the GPU.

## Responsible use

- Clips are made from other people's streams. Recording, editing and reposting them can
  break Twitch's, Instagram's or Facebook's terms, or the streamer's rights, unless you have
  permission. Get it before posting, and credit the streamer (`posts.credit` does this).
- Respect each platform's rate and posting limits. The defaults stay well inside them.
- Keep the review site private (see [Security notes](#security-notes)). It can post to
  your accounts.

## Contributing

Bug reports, fixes and ideas are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the
set-up, the checks and the commit style, and [SECURITY.md](SECURITY.md) to report a
security problem privately. Everyone taking part follows the
[Code of Conduct](CODE_OF_CONDUCT.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Citing

If you use stream-clips in research or a project, please cite it with the metadata in
[CITATION.cff](CITATION.cff) (GitHub's **Cite this repository** button reads it).
[codemeta.json](codemeta.json) holds the same metadata for software catalogs.

## License

[MIT](LICENSE). The Montserrat fonts in `assets/fonts` are under the SIL Open Font License
1.1 ([OFL-Montserrat.txt](assets/fonts/OFL-Montserrat.txt)).
