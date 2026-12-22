# Contributing

Thanks for helping. Bug reports, fixes, docs and new ideas are all welcome.

By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go through [SECURITY.md](SECURITY.md), not a public issue.

## Ways to help

| You want to | Do this |
|---|---|
| Report a bug | Open an issue with the **Bug report** form |
| Ask for a feature | Open an issue with the **Feature request** form |
| Fix something small (a typo, a wrong step) | Open a pull request straight away |
| Change how the pipeline works | Open an issue first, so we can agree on the approach before you write it |

## Set up

```bash
git clone https://github.com/slugb0t/stream-clips.git
cd stream-clips
python3.13 -m venv .venv
.venv/bin/pip install -r requirements.txt
pnpm --dir web install
```

You do not need a GPU, a Twitch account or a Meta app to work on most of the code. The tests use fakes for Twitch, the Graph API and the caption model.

Without an NVIDIA GPU, `requirements.txt` may not install. `pip install -c requirements.txt requests websockets pillow numpy` is enough for the unit tests, at the pinned versions; the ones that need the GPU, ffmpeg or the models skip.

## Check your change

These must pass before a pull request is merged:

```bash
python -m unittest discover -s tests   # tests that need the GPU, ffmpeg or models skip without them
pnpm --dir web test                    # when the review site changed
pnpm --dir web typecheck               # when the review site changed
```

CI runs these on every pull request and every push to `main`, with the test packages above, and also builds the review site (`pnpm --dir web generate`).

When `requirements.txt` or the code that calls MediaPipe or faster-whisper (`streamclips/layout.py`, `speaker.py`, `asr.py`) changes, a second workflow, ML packages, installs them on CPU and runs `tests/test_ml_packages.py`: our real calls into them on tiny inputs, so an update that renames or removes something we use fails there. It skips elsewhere; the file's docstring shows how to run it locally.

`tests/synthetic_pipeline.py` is an end-to-end check with a fake live stream. It needs ffmpeg and the GPU, so run it on a service host when you change recording, timing or rendering.

## Rules for the code

- **Nothing personal.** No IP addresses, host names, account names, people's names, email addresses, tokens or webhook URLs in code, docs, tests or commit messages. Use placeholders such as `<address>`, the addresses set aside for examples (`192.0.2.0/24`, `example.ts.net`), and made-up logins such as `example_streamer` in tests.
- **Secrets stay out of the config file and out of git.** They live in files under `/var/lib/clips/secrets` and `/etc/clips/secrets`, are read only by the `clips` user, and never appear in errors, logs or messages.
- **Nothing is posted unless the owner turns it on.** Publishing stays off by default, and every new way to post needs its own setting.
- **Settings live in the config file.** Nothing about one setup is hardcoded. A new setting needs a default in `streamclips/config.py` and a line in `config/clips.example.toml`.
- **A test for each change in behavior,** in `tests/` (Python) or `web/tests/` (the review site).
- **License header.** Each shell script has these two lines after the `#!` line, so the license travels with the file when someone copies it on its own. In a new script, put your own GitHub name and the year:

  ```bash
  # SPDX-FileCopyrightText: 2026 slugb0t
  # SPDX-License-Identifier: MIT
  ```

## Rules for the docs

- Plain language and short steps. Say why, not only what.
- The README, `config/clips.example.toml` and the code must agree.
- No em or en dashes. Use a plain hyphen or rewrite the sentence.

The documentation site lives in the separate `stream-clip-docs` repository, alongside
this checkout. The review app lives in `web/`.
Use the latest Node LTS (currently 26; Node 24.15 or newer also works) and pnpm 12.23.0:

```bash
cd ../stream-clip-docs
pnpm install --frozen-lockfile
pnpm build
```

Run `pnpm dev` there to preview it yourself. The build checks internal links.
See [the documentation contributor guide](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/contributing.md) for hosting and editing.
UI screenshots are added after both desktop and mobile layouts are approved for the fresh
and connected states. The [review checklist](https://github.com/slugb0t/stream-clip-docs/blob/main/docs/maintainers/ui-review.md) tracks that process.

## Commits

One line: `type: :gitmoji: Capitalized subject`, where the [gitmoji](https://gitmoji.dev) fits the type.

| Type | For | Example |
|---|---|---|
| `feat` | Something new for users | `feat: :sparkles: Add a clip editor to the site` |
| `fix` | A bug fix | `fix: :bug: Keep clips without speech from failing in the speaker filter` |
| `docs` | Docs only | `docs: :memo: Document the tighter-cut experiment` |
| `test` | Tests only | `test: :white_check_mark: Cover publish retries` |
| `ci` | The workflows | `ci: :construction_worker: Run the unit tests on every push` |
| `chore` | Everything else | `chore: :wrench: Keep LF line endings for scripts and units` |

## Pull requests

- Keep each one to one change.
- Fill in the template's checklist.
- Add a line to `CHANGELOG.md` under **Unreleased** for anything a user would notice.

## Releases (maintainers)

Versions follow [Semantic Versioning](https://semver.org): `MAJOR.MINOR.PATCH`. Tagged releases are the fixed versions to cite or install.

1. In `CHANGELOG.md`, rename **Unreleased** to `[X.Y.Z] - YYYY-MM-DD`, start a new empty **Unreleased**, and update the links at the bottom.
2. In `CITATION.cff`, set `version: "X.Y.Z"` and `date-released`. Set the same version in `streamclips/__init__.py`.
3. In `codemeta.json`, set `version` and `dateModified` (and `datePublished` on the first release).
4. Commit with `chore: :hammer: Release X.Y.Z` and merge it into `main`.
5. Tag that merge commit and push the tag: `git fetch origin && git tag -a vX.Y.Z -m "stream-clips vX.Y.Z" <merge commit> && git push origin vX.Y.Z`. `git log --reverse --oneline --first-parent -S'version: "X.Y.Z"' origin/main -- CITATION.cff | head -n 1` finds it: the commit that first set the version. Name it in the tag command, so nothing merged later gets into the release.
6. Make a GitHub release from the tag, with the changelog section as its notes.

Releases have no DOI yet. Once one does, add it to `CITATION.cff` (`doi`), `codemeta.json` (`identifier`) and the README.

## License

Contributions are licensed under the [MIT License](LICENSE), the same as the rest of the project.
