# Autopilot

The autopilot turns "the most popular videos on the channels and in the language
I care about" into an hourly publishing rhythm — without a YouTube API key.

## What it does

1. **Discover.** For the next source in the rotation it reads YouTube's public
   pages: a channel's *Popular* tab (`/videos?view=0&sort=p`) or the trending
   feed of a language (`/feed/trending?gl=..&hl=..`). Both are parsed from the
   page itself; no Cloud project, no quota, no OAuth.
2. **Clip.** The most popular video that was not used yet is queued as a normal
   SupoClip task (transcript, hook finder, captions, render). Videos shorter
   than `min_source_seconds` (default 8 minutes) or longer than
   `max_source_seconds` (default 3 hours) are skipped, so Shorts and trailers
   never waste a render.
3. **Buffer.** Finished clips wait in a pool. The autopilot keeps
   `buffer_target` (default 2) clips ready, so a full hour never has to wait for
   a render to finish.
4. **Publish.** At every full hour exactly one clip goes to the connected
   accounts. Sources rotate — channel, channel, language, channel, … — so
   consecutive hours alternate between them ("abwechselnd").

Everything runs while the autopilot is switched on: 24 hours a day, 7 days a
week. Turning it off stops discovery and publishing; already rendered clips stay
in the library.

## The hour is never doubled

`autopilot_settings.last_published_slot` stores the hour that was published
(`2026-11-22T14:00`). The cron job runs every minute, but a slot that is already
in that column is skipped, so restarts, a slow worker or two ticks in the same
minute cannot post twice for one hour. A slot is published within ten minutes of
the full hour; after that the hour is skipped instead of posting late.

`posts_per_hour` can be raised to 2 (`:00`, `:30`) or 3 (`:00`, `:20`, `:40`).
The default, 1, means the top of every hour.

## Settings

| Field | Default | Meaning |
| --- | --- | --- |
| `sources` | empty | `{"type": "channel"\|"language", "value": "..."}` entries, used round-robin |
| `enabled` | `false` | Publishing and discovery run only while this is on |
| `posts_per_hour` | `1` | 1 = every full hour |
| `buffer_target` | `2` | Rendered clips kept in reserve |
| `clips_per_video` | `1` | Clips published from one source video before the next source takes over (1 = strict alternation) |
| `min_source_seconds` | `480` | Shorter videos are skipped |
| `max_source_seconds` | `10800` | Longer videos are skipped |
| `target_account_ids` | `[]` | Connected accounts to post to (`[]` = all connected) |
| `timezone` | `Europe/Berlin` | Where the "full hour" is measured |
| `clip_length`, `caption_template`, `add_subtitles`, `source_watermark` | `auto` / `default` / on / on | Style of every clip |

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/autopilot` | Settings, pool, current slot, last decisions |
| `PATCH` | `/autopilot` | Change settings (`enabled`, `sources`, …) |
| `POST` | `/autopilot/preview` | Show the most popular videos of one source |
| `POST` | `/autopilot/refill` | Queue the next popular video now |
| `POST` | `/autopilot/publish-now` | Publish the next ready clip now |
| `DELETE` | `/autopilot/picks/{id}` | Drop one decision |
| `DELETE` | `/autopilot/picks` | Clear the decision history |

## Logs to watch

- `Autopilot queued <video> (<views>) from <source> as task <id>`
- `Autopilot published clip <id> from <source> at slot <hour> (n post(s))`
- `Autopilot tick failed for <id>` with a traceback if a workspace breaks.

If the tab shows `last_error`, that single message is also written to
`autopilot_settings.last_error`, e.g. when YouTube returns a page the parser
cannot read or when no social account is connected.
