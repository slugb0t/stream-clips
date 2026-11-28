# Security

## Reporting a problem

Please report security problems privately: on GitHub, open the **Security** tab of this repository and choose **Report a vulnerability**. Do not open a public issue for them.

Useful to include: what you found, how to reproduce it, which part (recording, the review site, publishing, the deploy scripts) and which commit. You should hear back within a week.

## What is covered

The code and docs in this repository, on their latest commit. Problems in Twitch, Meta, ffmpeg, faster-whisper or llama.cpp belong to those projects.

## How this project handles security

- **The review site is private.** It uses HTTP Basic auth without TLS and binds to `127.0.0.1` by default. Bind it to a private LAN or VPN address, or put a TLS reverse proxy in front; never expose it to the internet. `web.allow_from` limits which client addresses may connect, and form posts must come from the site itself (Origin or Referer check).
- **Secrets never go in the config file or in git.** The Twitch token, the Meta Page token and the Discord webhook live in `/var/lib/clips/secrets` (0600, `clips`); the review password lives in `/etc/clips/secrets/web_password` (0640, `root:clips`). Tokens and webhook URLs are scrubbed from errors and logs, and the commands that ask for them read them as hidden input and never print them.
- **Least access on Twitch.** The Twitch app is a public client with the device code flow and only the `user:read:chat` scope. The app never posts to Twitch.
- **Nothing is posted unless you turn it on.** Instagram and Facebook publishing are off by default. `clips ig logout` removes the Page token.
- **Model input is material, not instructions.** Chat messages and transcripts reach the caption model as material. Its output is cleaned (profanity, links, tags, mentions) before anyone sees it.
- **Services run as an unprivileged `clips` user** under systemd. Only the install script and the recorder manager run as root.
- **Local data stays local.** Recordings, transcripts, ratings and reports stay on your host. The app sends data only to Twitch (reading streams and chat), to Meta after `clips ig login` (posting and reading the posts' numbers), and to Discord when a webhook is stored.
