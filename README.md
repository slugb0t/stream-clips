# stream-clips

Self-hosted Twitch highlights, from chat reactions to captioned portrait clips.
Choose streamers and categories, review the clips, and decide what to share.
Speech recognition and caption drafting run locally, with no paid APIs or subscriptions.
Instagram and Facebook publishing are optional and off by default.

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="media/stream-clips-overview.png">
  <img src="media/stream-clips-tour.gif" alt="A desktop and mobile tour of Today, clip review, post analytics, and automation controls" width="1600" height="1160">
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
- Drafts post text and hashtags with a local model.
- Provides a review queue, clip editor, posting plan, and results tracking.

![Desktop clip grid and mobile Feed view for reviewing and approving highlights](media/stream-clips-review.png)

Review at your own pace. Switch between Grid and Feed on either device, edit the
video or caption, and approve the clips you want to share. Hold **2** or press and
hold the playing video for temporary **2× speed**.

![Desktop post analytics and mobile Settings with master pause and individual automation switches](media/stream-clips-results.png)

Track what works across platforms. Set your posting goal, choose an automatic
schedule, or pause the pipeline and individual stages from Settings.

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

[MIT License](LICENSE). The Montserrat fonts use the
[SIL Open Font License 1.1](assets/fonts/OFL-Montserrat.txt).
