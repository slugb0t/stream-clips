# stream-clips

Self-hosted Twitch highlights, from chat reactions to captioned portrait clips.
Choose streamers and categories, review the clips, and decide what to share.
Speech recognition and caption drafting run locally, with no paid APIs or subscriptions.
Instagram and Facebook publishing are optional and off by default.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="media/stream-clips-overview.png">
  <source media="(max-width: 600px)" srcset="media/stream-clips-tour-mobile.gif">
  <img src="media/stream-clips-tour.gif" alt="A tour of the desktop Today, clip review, and Results screens. Narrow screens show the mobile tour instead">
</picture>

*The app UI with fictional sample data and illustrative clip artwork. [Static overview](media/stream-clips-overview.png).*

## Start here

1. [Check the requirements](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/requirements.md): a Linux host, NVIDIA GPU, and your own Twitch developer app.
2. [Install stream-clips](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/install.md) and open the private review app.
3. Open **Settings** to [connect Twitch and add streamers](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/first-run.md), then [review your first clips](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/daily-use.md).

The app works on desktop and mobile. Twitch is required; Instagram, Facebook, and
Discord are [optional connections](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/connections.md). YouTube Shorts and TikTok use manual sharing/upload.

## What it does

- Records watched streamers only in the categories you choose.
- Finds chat activity spikes and renders captioned 1080x1920 clips.
- Drafts post text and hashtags with a local model, started on demand or on a shared llama.cpp server.
- Provides a review queue, clip editor, posting plan, and results tracking.

Review at your own pace. Switch between Grid and Feed on either device, edit the
video or caption, and approve the clips you want to share. Hold **2** or press and
hold the playing video for temporary **2× speed**.

Track what works across platforms. Set your posting goal, choose an automatic
schedule, or pause the pipeline and individual stages from Settings.

### Use a shared model server

By default the app starts its own llama.cpp server when there are captions to draft.
If you already run one for other tools, point the app at it in `/etc/clips/clips.toml`.
The app then never starts a second model, and waits while that server is away or busy.

```toml
[llm]
url = "http://<server address>:8080"
api_key_file = "/etc/clips/secrets/llm_api_key"  # one line, 0640 root:clips, never in clips.toml
model_name = "<model alias>"
slot = 1        # its own slot, so other users keep theirs
vision = true   # the server has the vision file; false skips images
```

Plain `http://` sends the key unencrypted, so keep the server on a private network or VPN,
or put it behind HTTPS. All settings are in [config/clips.example.toml](config/clips.example.toml).

### Choose between model servers

List several servers as `[[llm.servers]]` in `clips.toml`, or add them on the Settings page or
with `clips model add`. Servers added there must be on your private network. The app uses the
first one that is running and can do the job, or only the one you choose. Work that needs
images, such as the nudity check, waits for a model that can see.

```sh
clips model list
clips model add --url http://<server address>:8080 --vision --key   # asks for the key
clips model use auto        # or an id from the list
clips model switch <id>     # stop one Proxmox container, start the other
```

The switch is for two models that share a GPU and needs `[llm.proxmox]`. The app never switches
by itself.

## Documentation

The separate [stream-clip-docs repository](https://github.com/slugb0t/stream-clip-docs) contains the VitePress site, short guides, and detailed reference pages:

| You want to | Read |
|---|---|
| Set up your first instance | [Install](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/install.md) |
| Review, edit, and share clips | [Daily workflow](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/daily-use.md) |
| Fix a setup or recording problem | [Troubleshooting](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/guide/troubleshooting.md) |
| Operate and back up the service | [Commands](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/operations/commands.md), [files and backups](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/operations/files.md) |
| Understand the internals | [Pipeline](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/reference/pipeline.md), [API](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/reference/api.md) |

To preview the VitePress docs locally, use the latest Node LTS and pnpm:

```sh
cd ../stream-clip-docs
pnpm install --frozen-lockfile
pnpm dev
```

## Use responsibly

Keep the review app private. Get permission before recording or reposting someone
else's streams. Read [security and responsible use](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/operations/security.md).

## Contribute and cite

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and [SECURITY.md](SECURITY.md)
for private vulnerability reports. Everyone follows the [Code of Conduct](CODE_OF_CONDUCT.md).
Changes are listed in [CHANGELOG.md](CHANGELOG.md).

To cite the project, use [CITATION.cff](CITATION.cff) or GitHub's **Cite this repository**
button. [codemeta.json](codemeta.json) contains metadata for software catalogs.
To cite or install a fixed version, pick one from the [releases](https://github.com/slugb0t/stream-clips/releases).

[MIT License](LICENSE). The Montserrat fonts use the
[SIL Open Font License 1.1](assets/fonts/OFL-Montserrat.txt).
