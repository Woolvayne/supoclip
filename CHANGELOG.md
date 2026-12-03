# Changelog

What changed in SupoClip for people using the product. Newest dates are first.

Add a line here when a pull request changes something a user can see. Use **New**, **Improved**, **Fixed**, or **Under the hood**, describe the change in plain language, and link the pull request. Skip internal-only work, or fold it into one **Under the hood** line. Do not include customer names, email addresses, user IDs, or anything else private.

## 2026-12-07

- **New:** Die Workschleife kann jetzt zu einem einstellbaren Zeitpunkt starten und auf Wunsch bis zu vier Videos parallel verarbeiten (für Groq/OpenRouter). Wird eine laufende oder wartende Generierung gestoppt, startet die nächste trotzdem automatisch; auch parallele Worker-Callbacks können dasselbe Video nicht doppelt starten. Groq lässt sich jetzt auch als Analyse-LLM nutzen (`groq:llama-3.3-70b-versatile`) und wird bei einer Groq-only-Installation automatisch gewählt. ([#28](https://github.com/Woolvayne/supoclip/pull/28))
- **Improved:** Die YouTube-Quellenanzeige nutzt jetzt das mitgelieferte YouTube-Logo ohne Hintergrund und zeigt daneben nur noch den Kanalnamen — im Video und in der Kopfzeile der Aufgabe. Andere Plattformen behalten ihre Textanzeige. ([#28](https://github.com/Woolvayne/supoclip/pull/28))
- **Under the hood:** Lokales Whisper bleibt installiert, ist aber nicht mehr als Transkriptionsprovider oder automatischer Fallback wählbar; alte `TRANSCRIPTION_PROVIDER=whisper`- und Whisper-Fallback-Einstellungen können keine lokale Transkription mehr auslösen. ([#28](https://github.com/Woolvayne/supoclip/pull/28))
- **New:** Jede Generierung zeigt jetzt, **womit sie transkribiert wurde**: ein Badge in der Kopfzeile der Aufgabe (`Groq (Cloud) · 12s`, `Whisper (lokal) · 4:10`, `aus dem Cache`), beim Darüberfahren mit der Zeichenzahl. Während der Verarbeitung steht live „Transcribing with Groq (cloud)…“ im Fortschritt. Der Transkriberer, die Dauer und die Herkunft des Keys landen zusätzlich in den Phasen-Zeiten der Aufgabe — damit ist Schluss mit der Frage, ob Groq wirklich benutzt wird. ([#27](https://github.com/Woolvayne/supoclip/pull/27))
- **Improved:** Der Start zeigt jetzt die **letzten Phasen-Zeiten aus dem Worker-Log** (`provider=groq key_source=admin seconds=12.4`, `transcript stage`, `analysis stage`, `stage render`). Damit ist ohne Terminal sichtbar, welcher Transkriber tatsächlich gelaufen ist und wo die Zeit bleibt; die Zeilen landen auch in `C:\SupoClip\logs\transkription.txt`. ([#26](https://github.com/Woolvayne/supoclip/pull/26))
- **Fixed:** Rendern nutzt jetzt die Kerne, die die Maschine hat. Der Worker war fest auf **zwei** Kerne begrenzt (`taskset -c 0,1`, `SUPOCLIP_MAX_CPU_CORES=2`) — auf einem größeren Server blieben damit drei Viertel der Leistung ungenutzt, und ein fertiger Clip brauchte ein Vielfaches der nötigen Zeit. Jetzt bekommt der Worker alle Kerne minus einer Reserve für Frontend, Backend und Datenbank (höchstens 8); `SUPOCLIP_MAX_CPU_CORES` in `.secrets.env` überschreibt das. ([#25](https://github.com/Woolvayne/supoclip/pull/25))
- **Improved:** Auf kleinen Maschinen (≤ 2 Kerne) rendert der Encoder mit x264 `veryfast` und CRF 20 statt `medium`/CRF 19 — sichtbar gleichwertig, aber deutlich schneller; auf größeren Maschinen bleibt es beim Qualitätsstandard. Beides ist über `SUPOCLIP_X264_PRESET` und `SUPOCLIP_FINAL_CRF` einstellbar. ([#25](https://github.com/Woolvayne/supoclip/pull/25))
- **Fixed:** Der Key aus `GroqKey-setzen.bat` kommt jetzt auch dort an, wo das Backend ihn liest. `/var/lib/supoclip/groq.key` liegt außerhalb des Checkouts, wurde vom Update-Skript aber nicht übernommen — es regenerierte `.secrets.env` ohne `GROQ_KEY`, also lief die Transkription weiter auf der CPU. Das Update-Skript liest die Datei jetzt ein, übernimmt sie in `.secrets.env` und lässt sie gegen einen älteren Key aus der Konfiguration gewinnen (der Key, den man gerade bewusst gesetzt hat, ist der richtige). ([#24](https://github.com/Woolvayne/supoclip/pull/24))
- **Improved:** Der Start prüft den Groq-Key einmal gegen die Groq-API und sagt es deutlich: `Groq-Key geprueft: gueltig` — oder `[WARNUNG] Groq lehnt den Key ab (HTTP 401)` mit Hinweis auf einen neuen Key. Ein abgelehnter Key war bisher unsichtbar und führte nur dazu, dass jedes Video minutenlang lokal transkribiert wurde. ([#24](https://github.com/Woolvayne/supoclip/pull/24))
- **Improved:** Das Startfenster schließt sich am Ende nicht mehr von selbst und zeigt die entscheidenden Zeilen (`Transkription: … - Key-Quelle: …`) noch einmal als eigenen Block, bevor es auf einen Tastendruck wartet. ([#23](https://github.com/Woolvayne/supoclip/pull/23))

## 2026-12-06

- **New:** `scripts/selfhost/GroqKey-setzen.bat` hinterlegt den Groq-Key mit einem Doppelklick (als Administrator) auf der eigenen Maschine: Er landet in `/var/lib/supoclip/groq.key` (`chmod 600`, außerhalb des Git-Checkouts, übersteht jedes Update), das Backend liest ihn bei jedem Task neu — **kein Neustart nötig** — und das Skript fragt danach `/health/transcription` ab und zeigt an, ob wirklich über Groq transkribiert wird. Der Key selbst steht nicht in der Datei, er kommt aus der Zwischenablage. `GET /health/transcription` nennt jetzt zusätzlich `groq_key_source` (`environment`, `admin`, `key_file`), damit sichtbar ist, woher der Key kommt. ([#20](https://github.com/Woolvayne/supoclip/pull/20))

## 2026-12-05

- **Fixed:** A Groq key entered under *Admin → Runtime settings* is now actually used. An older self-host launcher exported `TRANSCRIPTION_PROVIDER=whisper` whenever it could not see a key in its own environment; that variable beat the stored key, so transcription stayed on the local CPU and the key looked broken. With a key in the admin settings the backend now ignores that inherited default and logs why; `SUPOCLIP_FORCE_LOCAL_WHISPER=1` still pins local Whisper on purpose. ([#19](https://github.com/Woolvayne/supoclip/pull/19))

## 2026-12-04

- **Fixed:** The self-host secret file `.secrets.env` — which holds the Groq key, the OpenRouter key and the database password — can no longer be committed by accident. `.gitignore` covered `.env` and `.env.*`, but not `.secrets.env`, so the file the update script writes into the checkout was invisible to `git status`'s ignore rules and would have landed in the repository on the next `git add -A`. ([#18](https://github.com/Woolvayne/supoclip/pull/18))

## 2026-12-03

- **New:** The **Autopilot** tab in the left sidebar clips the most popular videos of your channels and your language and publishes one clip at the top of every hour — 24/7 while it is on. It needs no YouTube API key: the *Popular* tab of a channel and the trending feed of a language are read directly, videos shorter than eight minutes (Shorts, trailers) are skipped, and the sources alternate hour by hour. Rendered clips wait in a buffer, so a full hour never has to wait for a render. `GET /autopilot` shows the next slot, the buffer, the last decisions and any error; `autopilot_settings.last_published_slot` makes sure a restart can never post one hour twice. Details in `docs/autopilot.md`. ([#17](https://github.com/Woolvayne/supoclip/pull/17))

## 2026-12-02

- **Fixed:** Videos are no longer transcribed on the CPU when a Groq key is configured. The self-host launcher used to write `TRANSCRIPTION_PROVIDER=whisper` whenever it did not find a key in its own environment, which silently overrode a key stored in Admin -> Runtime settings - so every video was transcribed locally and took minutes instead of seconds. The launcher now leaves the provider unset unless a key is visible, and the green start screen shows the transcriber that is really active: `groq (schnell)` in green, or `LOKAL WHISPER (langsam!)` in red with a hint where to store the free key. With `SUPOCLIP_FORCE_LOCAL_WHISPER=1` the old behaviour stays available on purpose. ([#16](https://github.com/Woolvayne/supoclip/pull/16))

- **Improved:** A slow task now says where the time went instead of just staying on "processing". The log names each stage - `transcript stage 12.4s (generated, provider=groq)`, `analysis stage 41.0s (6 clip(s) planned)`, `render 6 clip(s) took 63.4s` - and each provider run logs its own duration, with a warning when local Whisper is the one doing the work. `GET /health/transcription` exposes the active provider, fallback and whether a Groq key was found, so the state can be checked without reading logs. ([#16](https://github.com/Woolvayne/supoclip/pull/16))

## 2026-11-30

- **Improved:** Transcription is now fast by default. SupoClip sends a small audio track to Groq's hosted Whisper, which transcribes roughly 160x faster than real time and whose free plan covers 8 hours of audio per day without a credit card. Long sources are split into pieces under the 25 MB upload cap and the word timings are stitched back onto the full timeline, so karaoke captions stay in sync. If Groq has no key, runs out of quota or errors out, SupoClip falls back to local Whisper (or AssemblyAI) instead of failing the task. A Groq key that is already stored anywhere is reused automatically - `GROQ_API_KEY`, `GROQ_KEY`, `GROQ_API_TOKEN`, `GROQ_TOKEN`, an OpenAI-compatible key pointing at Groq, a key saved in the admin settings, or a `gsk_...` entry the self-host script finds in `.secrets.env` or `backend/.env` - so an existing setup needs no new configuration. Keep `TRANSCRIPTION_PROVIDER=assemblyai` / `whisper` to stay on the old path; `TRANSCRIPTION_FALLBACK_PROVIDER` chooses the backup. ([#11](https://github.com/Woolvayne/supoclip/pull/11))

- **Fixed:** A backend restart during an update no longer breaks the page. While the backend starts, requests for tasks, shares, social, workflows and auto-clips are retried for a moment instead of failing, and the browser gets a short "backend unavailable, retry" answer instead of a raw socket error in the log. A clip download that is cut off halfway through now simply ends, so the player requests the missing part again instead of the server dumping the whole socket object into the log. ([#12](https://github.com/Woolvayne/supoclip/pull/12))

- **Fixed:** Starting SupoClip with `SupoClip.bat` no longer ends in a window that waits for a key press. When everything is up, the window shows the finished address, keeps it in `C:\SupoClip\AKTUELLE_URL.txt` and on the clipboard, and closes by itself after 20 seconds. Only a real failure stops and waits for a key, and it now says which exit code it failed with and where the log is. ([#13](https://github.com/Woolvayne/supoclip/pull/13))

- **Fixed:** Wenn die Seite nicht lädt, sagt der Selbsttest das jetzt auch. Die Prüfung schaut nicht mehr nur auf HTTP 200, sondern darauf, ob die Antwort echten SupoClip-Inhalt hat und ob das mitgelieferte JavaScript-Bundle abrufbar ist - vorher galt eine Fehlerseite oder eine Seite mit fehlenden Chunks als "OK". Schlägt die Prüfung fehl, baut der nächste Lauf das Frontend neu, und der Supervisor startet einen laufenden, aber kaputten Next-Server nach zwei Fehlversuchen von selbst neu. ([#14](https://github.com/Woolvayne/supoclip/pull/14))
- **Improved:** Leichtere Seiten: PostHog wird erst im Leerlauf nach dem ersten Aufbau geladen (auf einer Self-Host-Instanz ohne Key gar nicht), die Landingpage-Abschnitte unterhalb des Heros kommen als eigene Chunks, und an den Browser gehen nur noch die Übersetzungen, die Client-Komponenten wirklich benutzen. Das sind rund 90 KB weniger HTML pro Seite (Landingpage 505 auf 415 KB, Anmeldung 309 auf 219 KB). Dazu: kein `X-Powered-By`-Header, keine Source Maps im Browser, optimierte Paket-Importe. ([#14](https://github.com/Woolvayne/supoclip/pull/14))

- **Fixed:** Ein Update kann nicht mehr „FERTIG" melden, obwohl es gar nicht durchgelaufen ist. Bisher brach der Build ab, wenn die Beispiel-Galerie (ein externer Server) nicht erreichbar war - die alte Frontend-Version lief weiter, der Selbsttest war zufrieden und das Fenster sagte OK. Der Build kommt jetzt ohne diesen externen Aufruf durch (die Beispiel-Seite zeigt an dieser Stelle einen kurzen Hinweis), und ein gescheiterter Lauf wird als Warnung mit Exit-Code und Logauszug gemeldet statt als Erfolg. Einen dritten Komplett-Neubau nach zwei Fehlschlägen gibt es nicht mehr - der kostete auf einem kleinen VPS mehrere Minuten. ([#15](https://github.com/Woolvayne/supoclip/pull/15))
- **Under the hood:** Backend-Aufrufe, die länger als 3 Sekunden brauchen, stehen jetzt als eine Zeile in `frontend.log` (`[backend-proxy] slow GET /tasks took 4200ms`), damit eine zähe Seite einem Endpunkt zugeordnet werden kann. ([#15](https://github.com/Woolvayne/supoclip/pull/15))

## 2026-11-27

- **New:** Workflows. Watch a YouTube channel and every new upload is clipped automatically — add the channel by link or @handle on the new Workflows tab, and each new video becomes a highlights task with your usual settings minutes after it goes up. Existing uploads are never clipped as backlog, a video you already queued by hand is not processed twice, and pausing a workflow stops the clipping until you turn it back on. ([#2](https://github.com/Woolvayne/supoclip/pull/2))
- **New:** Three more animated caption styles that change the shape of your subtitles instead of only their look: Caption Card puts each line on a clean paper card in the lower third, One Word shows one huge word at a time, and Lower Third draws a broadcast-style name bar with an accent block. Unlike the existing animated styles, they keep the same shape at every edit intensity, and the clip's title is drawn in the style's own font. ([#3](https://github.com/Woolvayne/supoclip/pull/3))

## 2026-11-22

- **New:** Fixed posting times. In a workflow, switch scheduled publishing from "every 2 hours" to "fixed clock times" and add the slots you want — 19:00, then 20:00, then 21:00 — and SupoClip posts the clips at exactly those times in the workflow's timezone, rolling into the next day when it runs out of slots. ([#10](https://github.com/Woolvayne/supoclip/pull/10))
- **Fixed:** Publishing to Buffer shows the caption you wrote instead of a block of JSON. Caption drafts that come back as the model's raw JSON object are now read properly — with stray code fences, trailing commas, single quotes or a cut-off answer — and never end up in the post description, title or hashtags. ([#9](https://github.com/Woolvayne/supoclip/pull/9))
- **Improved:** The source credit in the video is bigger and names the platform before the creator, for example "Credit: YouTube · Kanalname", so viewers can see where the clip came from at a glance. Custom credit text stays exactly as typed, and uploads keep the plain "Credit: Kanalname". ([#9](https://github.com/Woolvayne/supoclip/pull/9))
- **Fixed:** Buffer publishing works again: a post is only reported as published once Buffer confirms it was sent, a rejected post shows Buffer's own error instead of a false success, and clips keep their public video link long enough for Buffer to fetch them, including posts scheduled hours ahead. ([#7](https://github.com/Woolvayne/supoclip/pull/7))
- **New:** Workschleife. Paste several video links and SupoClip works through them one after another with a CPU cooldown between renders, publishing each finished clip on its own schedule — so an overnight run does not melt the machine. ([#7](https://github.com/Woolvayne/supoclip/pull/7))

## 2026-11-21

- **Improved:** The site footer now shows SupoClip's full operating company imprint, including its registered address and contact phone number. ([#547](https://github.com/FujiwaraChoki/supoclip/pull/547))
- **Fixed:** Clips from very long YouTube videos (six hours and up, including day-long streams) no longer fail on every try. SupoClip now downloads just the parts it needs from them instead of falling back to the whole video, and a video too large to download in full now fails right away with a clear message instead of after a long wait. ([#544](https://github.com/FujiwaraChoki/supoclip/pull/544))
- **Improved:** The pricing modal shows the full Self-hosted card again, with what self-hosting includes and a direct link to the self-hosting guide alongside the hosted plans. ([#532](https://github.com/FujiwaraChoki/supoclip/pull/532))
- **Improved:** Self-hosted installs are no longer capped by the hosted video length limit. YouTube, Twitch, Kick, and uploaded videos are no longer rejected at 90 minutes (upload size, download size, and processing time limits still apply), and the create screen no longer shows a video-length limit on self-hosted setups. ([#525](https://github.com/FujiwaraChoki/supoclip/pull/525))
- **New:** An Examples page at /examples shows real clips SupoClip made from public videos (podcasts and interviews, gaming streams and vlogs), with each clip's hook title, length, virality score and caption style. Hover a clip to preview it, click or tap to play it with sound, filter by category, and follow the credit to the creator's original video. ([#527](https://github.com/FujiwaraChoki/supoclip/pull/527))
- **Improved:** Pricing shows each plan's two limits side by side: video per month and the longest single video. When a video is over Pro's limit, the prompt offers "Upgrade to Creator (up to 180 min per video)" straight to checkout next to the part picker, and a livestream that is still going, or a video whose length can't be read, gets a plain explanation instead of an error. ([#522](https://github.com/FujiwaraChoki/supoclip/pull/522))
- **New:** Clip part of a long video. When a YouTube video, Twitch or Kick VOD, or upload is longer than your plan's per-video limit, pick the part you want (up to your plan's limit) and SupoClip clips just that part. Only the part is downloaded and processed, only its minutes count toward your month, and clip times still show where each moment sits in the full video. ([#521](https://github.com/FujiwaraChoki/supoclip/pull/521))
- **Improved:** Pro now takes videos up to 2 hours long (was 90 minutes), from YouTube, Twitch, Kick or an upload. Creator stays at 3 hours per video, and monthly minutes are unchanged. ([#520](https://github.com/FujiwaraChoki/supoclip/pull/520))
- **Fixed:** Uploads you left unfinished, for example by closing the tab on your phone mid-upload, no longer block new uploads with "Upload limit reached". Closing the page now cancels the upload, and an upload that has sent nothing for three hours no longer counts against your limit. Slow uploads that keep making progress are never cut off. ([#524](https://github.com/FujiwaraChoki/supoclip/pull/524))
- **New:** Team workspaces and a Team plan with seat-based pricing. Create a shared workspace to pool monthly video hours (60 hours and 3 seats included, plus 15 extra hours for each additional seat) and AI edits across your editors, invite teammates by email with Owner, Admin, and Member roles, set optional per-member monthly video and AI edit limits, switch workspaces from the sidebar once you belong to a team, and adjust seats directly from Settings → Team & workspaces. ([#500](https://github.com/FujiwaraChoki/supoclip/pull/500))
- **Improved:** The bottom of the sidebar is now a single account row: your name, the minutes you have left this month with a ring that fills as you use them, and What's new right beside it. Click it for the theme, team actions and sign out, and hover Usage to see this month's limit in every workspace you belong to, including your own limit inside a team. ([#500](https://github.com/FujiwaraChoki/supoclip/pull/500))
- **New:** Dynamic edits. Pick an edit intensity and your clips are edited the way short-form editors do it: Subtle adds outlined subtitles and a quiet music bed, Bold adds Hormozi-style captions on a dark pill, word by word with the key word boxed, and punch-ins that hold, and Max adds heavy outlined caps, a reframe on almost every line, louder hits and the odd flash at a cut. Sound effects land only on cuts and on-screen moments, the music comes from 53 free-to-use tracks in seven moods (the AI picks one, or you do), and swear words are bleeped and shown as f*** in the captions. The clip's title is drawn to match the caption style you picked (a white label that hugs each line for the clean styles, big outlined type in the style's own colours for the loud ones), with the number or key word marked, sized to its length, at the top of the clip or just under a head it would otherwise cover. Three animated caption styles come with it (Highlighter, Emoji Drop and Behind Head); change the intensity of clips you already have on the results page, or fine-tune single effects in the clip studio. ([#479](https://github.com/FujiwaraChoki/supoclip/pull/479))
- **Fixed:** Clip titles keep the sign that belongs to a number (90%, $40) and all titles of one video use the same capitalisation. ([#479](https://github.com/FujiwaraChoki/supoclip/pull/479))
- **Improved:** The homepage has a Dynamic edits section: play one clip at Off, Subtle, Bold and Max and switch between them while it plays. ([#479](https://github.com/FujiwaraChoki/supoclip/pull/479))
- **Fixed:** Gaming clips from streams where the camera sits in a circle now get the camera on top and the game below. Before, a calm scene could be cropped onto the streamer's face, hiding the game. ([#501](https://github.com/FujiwaraChoki/supoclip/pull/501))
- **Fixed:** In gaming clips where the game's own subtitles are left without captions, one or two leftover words no longer stay frozen on screen for many seconds, and stray scraps of a subtitled line are no longer captioned on their own. ([#499](https://github.com/FujiwaraChoki/supoclip/pull/499))

## 2026-11-20

- **Improved:** Captions no longer repeat what a game already writes on screen. When a game shows its own subtitles for a character's line, SupoClip leaves its captions off for that voice, and a stray sound heard as a word in a video without speech gets no caption either. What you say yourself is captioned as before. ([#493](https://github.com/FujiwaraChoki/supoclip/pull/493))
- **Fixed:** Gaming clips no longer show a channel logo or a drawn avatar as if it were your camera. The logo is cut out and set as a small sticker at the top of the clip, out of the way of the game. When the game stands still beside your camera, such as on the character's phone, the part of the picture that matters fills the space under your camera, without your camera in it a second time and without blurred bars. A streamer shown without a camera frame is no longer repeated in the game picture below, and the frame goes back to the game when they leave the screen. ([#493](https://github.com/FujiwaraChoki/supoclip/pull/493))
- **Fixed:** Edited videos keep their on-screen text: a caption, title card or map label that a full-height crop would cut through now keeps the whole picture, and a drawn map is no longer cropped as if it were gameplay. ([#493](https://github.com/FujiwaraChoki/supoclip/pull/493))
- **Fixed:** A video with almost no speech, such as gameplay with music and no commentary, could come back as a clip under a second long. Cutting long pauses now checks the silence before the first word and after the last one for action, the way it already did between words, and a selected moment is never trimmed to less than three seconds. When such a video is built from chapters with title cards, like a comparison, the clip is now the first whole chapter instead of the first 30 seconds, which used to stop halfway through it. ([#492](https://github.com/FujiwaraChoki/supoclip/pull/492))
- **Fixed:** A gameplay stream keeps the camera-on-top layout through cutscenes and conversations where a game character's face is larger than yours, and footage of a person filmed in real life is no longer framed as gameplay. ([#497](https://github.com/FujiwaraChoki/supoclip/pull/497))
- **New:** Turn on publish emails under Settings → Notifications to get an email as soon as a clip finishes publishing to a connected social account, with a direct link to the live post. ([#496](https://github.com/FujiwaraChoki/supoclip/pull/496))
- **Fixed:** TikTok publishing is back: connect a TikTok account and publish or schedule clips directly as public or private posts again. If an account hits TikTok's daily posting limit, SupoClip now explains the limit clearly instead of retrying automatically. ([#494](https://github.com/FujiwaraChoki/supoclip/pull/494))
- **Fixed:** When no strong moment is found and SupoClip makes a starter clip instead, videos whose length isn't a whole number of seconds can now be opened in the clip studio. ([#422](https://github.com/FujiwaraChoki/supoclip/pull/422))
- **Fixed:** Starter clips made before that fix, and starter clips built from an earlier analysis of the same video, also open in the clip studio now instead of asking you to retry in a minute. ([#422](https://github.com/FujiwaraChoki/supoclip/pull/422))
- **Fixed:** Creating an account failed on fresh self-hosted installs with a generic "Failed to create account" because the database setup lagged the app by a few columns and tables. New installs now create the full schema, existing installs can catch up with one command (see the troubleshooting guide), and SupoClip warns at startup when its database is out of date. Sign-in and sign-up also say when the server, not the form, is the problem. ([#481](https://github.com/FujiwaraChoki/supoclip/pull/481))
- **Fixed:** Self-hosted installs no longer show YouTube imports as degraded from the start. The status page and the library banner begin as operational and only warn when an operator posts an incident. ([#481](https://github.com/FujiwaraChoki/supoclip/pull/481))
- **Improved:** Gaming clips handle more streams: compilations give every streamer their own camera panel instead of a crop that cut the cameras off, a camera that changes size mid-clip is followed, streamers shown without a camera frame get a head-and-shoulders panel, and the camera is found in clips where a game cutscene used to hide it. Reaction videos with a small logo are no longer framed as gameplay. ([#482](https://github.com/FujiwaraChoki/supoclip/pull/482))
- **Improved:** Side-by-side comparison videos (two games next to each other) stack the two pictures instead of cropping through the divider, a stream keeps the camera-on-top layout when the game stands still, such as on the map, in a menu or on the character's phone, and cameras with a faint or decorated border are found more often. ([#483](https://github.com/FujiwaraChoki/supoclip/pull/483))

## 2026-11-19

- **Improved:** Gameplay streams are framed for vertical video: your camera sits on top and the game fills the rest, with the minimap kept, instead of a crop around your camera that cut the game off. Works for single-streamer videos with a camera on screen, including story games without a HUD. ([#471](https://github.com/FujiwaraChoki/supoclip/pull/471))
- **New:** Change the email address you sign in with from Settings → Account. You confirm with a code sent to your current address, then a code sent to the new one. Your receipts move to the new address too, your other devices are signed out, and the old address gets a notice. ([#464](https://github.com/FujiwaraChoki/supoclip/pull/464))
- **Improved:** Individual creators can now self-host SupoClip and monetize their clips without asking: post to your own YouTube, TikTok, Reels and Shorts channels, earn from them, and join clipping campaigns that let you clip the content. Companies, agencies, freelance client work, team use and paid hosting still need written permission. The README has a short license FAQ, and the website's license wording is updated. Hosted plans are unchanged. ([#467](https://github.com/FujiwaraChoki/supoclip/pull/467))
- **Fixed:** A fully refunded subscription is now recorded as "Refunded" in cancellation reports instead of looking like a billing-risk (fraud or dispute) cancellation. The subscription still ends on a full refund; only disputes and fraud warnings are reported as billing risk. ([#466](https://github.com/FujiwaraChoki/supoclip/pull/466))
- **Fixed:** Some large uploads failed with a generic gateway error when you started a generation from them. Long recordings saved as fragmented MP4 (an option in recorders such as OBS) are now measured in about a second instead of reading most of the file. If a file still takes too long to read, SupoClip now says so and suggests re-exporting it with fast start ("optimize for web") or uploading a shorter or smaller file. No minutes are used. ([#463](https://github.com/FujiwaraChoki/supoclip/pull/463))
- **Fixed:** On some Safari versions, finishing checkout could show an error page on Settings instead of the thank-you note. The thank-you now appears with a simple fade when the browser cannot draw the wave. ([#462](https://github.com/FujiwaraChoki/supoclip/pull/462))
- **Fixed:** Pages no longer crash for people whose browser translates the site automatically, and Try again on the error page now reloads the page instead of leaving it stuck. ([#460](https://github.com/FujiwaraChoki/supoclip/pull/460))
- **Fixed:** A video no longer fails when file storage briefly rate-limits a download. SupoClip waits a moment and tries again before giving up. ([#461](https://github.com/FujiwaraChoki/supoclip/pull/461))
- **Under the hood:** Hosted SupoClip can add extra video workers when the queue backs up and remove them once they are idle, without stopping any video that is being made. It is off until switched on. ([#455](https://github.com/FujiwaraChoki/supoclip/pull/455))

## 2026-11-18

- **Fixed:** A clip generation no longer stalls for hours when its render server is briefly too busy to reach the job queue. The server waits longer and retries the connection instead of stopping, so queued generations keep moving. ([#449](https://github.com/FujiwaraChoki/supoclip/pull/449))
- **Fixed:** Background workers keep running when the job queue restarts or drops a connection. They reconnect and retry instead of stopping, and a connection that goes silent is given up after 30 seconds instead of leaving a worker idle for many minutes, so generations, scheduled posts and studio AI edits carry on. ([#449](https://github.com/FujiwaraChoki/supoclip/pull/449))
- **New:** After you subscribe or change plans, your plan card on Settings turns into a thank-you note with a colourful wave, and back into your upgraded plan when you click Done. ([#440](https://github.com/FujiwaraChoki/supoclip/pull/440))
- **Fixed:** The MCP tool for waiting on a generation returns by the requested timeout, even when the next status check is delayed or the API stalls. ([#442](https://github.com/FujiwaraChoki/supoclip/pull/442))
- **Improved:** SupoClip's new source license allows noncommercial self-hosting and forks. Internal business use, paid hosting, and other commercial use require written permission. The website footer links to the license, and Settings → About links to the original project and website. ([#441](https://github.com/FujiwaraChoki/supoclip/pull/441))
- **New:** Join the SupoClip Discord community from the homepage, changelog, or site footer to share clips, get editing tips, and vote on feature ideas. ([#437](https://github.com/FujiwaraChoki/supoclip/pull/437))
- **Under the hood:** Every feedback message, bug report, sales question and cancellation reason now also reaches the team's assistant chat, alongside Discord, with the same retries. Admins see it in the webhook list and can switch it off or test it. ([#435](https://github.com/FujiwaraChoki/supoclip/pull/435))
- **Fixed:** Feedback delivery no longer ties up the app during slow webhooks, retries stop reliably, and deleting an account clears saved feedback email addresses atomically. ([#433](https://github.com/FujiwaraChoki/supoclip/pull/433))

## 2026-11-17

- **Improved:** Clips with b-roll, handheld or POV footage, or a drone shot now fill the vertical frame with a crop on the action instead of showing the picture as a thin strip on a blurred background. Screenshots, documents, side-by-side comparisons and group shots still show the full picture, so nothing important is cut off. A single graph or slide cut into a talking-head clip is shown in full without shrinking the speaker for the rest of the clip. ([#432](https://github.com/FujiwaraChoki/supoclip/pull/432))
- **Fixed:** A stacked clip no longer shows the same person in both halves. In a handheld shot the layout now changes between stacked and a single crop the moment someone leaves the picture or the camera closes in on one person, and the crop stays on a person through a fast camera move. ([#470](https://github.com/FujiwaraChoki/supoclip/pull/470))
- **Under the hood:** Feedback, bug reports, sales questions and cancellation reasons sent from the app are now kept and followed up from one inbox, so none get lost when a chat channel is down. ([#433](https://github.com/FujiwaraChoki/supoclip/pull/433))

- **New:** A guide to clipping GTA 6 on the blog: what clipping campaigns pay, which clips get taken down, and the steps from a stream recording to finished vertical clips. It includes a payout calculator you can adjust to your own numbers. ([#431](https://github.com/FujiwaraChoki/supoclip/pull/431))
- **New:** New accounts get a welcome tour on their first visit. It opens with a short animation, shows how to make a first clip, then goes to each page in turn: Library, Social and Analytics, Agents & API and Settings, and ends back on Create at the link field. It can be skipped at any step. ([#423](https://github.com/FujiwaraChoki/supoclip/pull/423))
- **Improved:** Free accounts see what a plan gets them above the link field, with a short animation of a long video being cut into clips. The plan picker's self-hosting option is now a small link. ([#423](https://github.com/FujiwaraChoki/supoclip/pull/423))
- **Fixed:** Uploads and other requests are less likely to fail because the database ran out of connections. A server that has gone quiet, such as the previous release while it drains, now gives its unused database connections back after 10 minutes instead of holding them indefinitely. ([#428](https://github.com/FujiwaraChoki/supoclip/pull/428))
- **Fixed:** The clip studio no longer fails to open, or to start an export, when several clips load at the same moment. A request now uses one database connection at a time, the export list stops piling up refreshes behind a slow one, checking an export's file in storage no longer holds a connection, and a briefly busy server says to try again in a few seconds instead of showing a generic error. ([#429](https://github.com/FujiwaraChoki/supoclip/pull/429))
- **Fixed:** Creating a generation no longer fails when old deployments fill the database connection limit. Connection pools are bounded, and deployments require the previous release to be retired before another is staged. ([#427](https://github.com/FujiwaraChoki/supoclip/pull/427))

- **Fixed:** House promo codes in referral links or entered before checkout are recognised again when billing uses multiple payment accounts. Code validation now uses the same payment account as checkout. ([#382](https://github.com/FujiwaraChoki/supoclip/pull/382))
- **Fixed:** Long YouTube downloads save completed sections so a connection failure has less video to download again. Series jobs show a range for the wait, and the task page tells you when a download is taking longer than expected. ([#426](https://github.com/FujiwaraChoki/supoclip/pull/426))

## 2026-11-16

- **Fixed:** Exporting a clip while its clips are being regenerated no longer hangs and then fails. You're asked to try again in a moment, and if the clip was replaced you're told it's gone. ([#419](https://github.com/FujiwaraChoki/supoclip/pull/419))
- **Improved:** Accounts can process two videos at once, reducing waits when several videos are queued. ([#418](https://github.com/FujiwaraChoki/supoclip/pull/418))

- **Under the hood:** Hosted deployments can switch new requests to a ready frontend and API while uploads and downloads on the previous release finish. ([#412](https://github.com/FujiwaraChoki/supoclip/pull/412))

## 2026-11-15

- **Fixed:** Changing a project's settings no longer adds the next sentence to the end of a clip that stopped right before it. ([#401](https://github.com/FujiwaraChoki/supoclip/pull/401))
- **Fixed:** Every clip's sound now fades out over its last fraction of a second, so the end never clicks. The same goes for trimmed and split clips and for studio exports. ([#401](https://github.com/FujiwaraChoki/supoclip/pull/401))
- **Improved:** A host or presenter talking to the camera on their own is framed as a tight crop on their face and shoulders, with the eyes near the top third, instead of the whole picture shrunk into a band with a blurred fill below. Their hand gestures no longer make the clip fall back to the full frame. Only a face too small or too low to crop sharply still gets the full picture. ([#402](https://github.com/FujiwaraChoki/supoclip/pull/402))
- **Fixed:** Long videos processed with Claude Haiku have more room for their outlines, reducing incomplete outlines in series, topic, recap and trailer runs. ([#396](https://github.com/FujiwaraChoki/supoclip/pull/396))

- **New:** Settings → Agents & API shows how to connect Claude, ChatGPT or Grok: open the assistant's connector page, paste the SupoClip server URL and sign in. No key to copy. Each assistant lists which of its plans support this. Claude Code can sign in the same way. API keys moved into one tidy list with a Create key button; a new key opens with its Cursor and local config filled in. ([#403](https://github.com/FujiwaraChoki/supoclip/pull/403))

## 2026-11-14

- **Improved:** Interview clips are framed shot by shot instead of shrinking the whole video into a strip. When both people are on camera, each gets their own half of the screen, stacked; a close-up of one person becomes a tight crop on their face; on-screen graphics and b-roll are shown in full. The layout changes exactly on the video's own cuts. ([#392](https://github.com/FujiwaraChoki/supoclip/pull/392))
- **Fixed:** Long Twitch and Kick videos download the parts your clips use, instead of the whole stream, and a download that is still receiving data is no longer cut off after a few minutes. ([#394](https://github.com/FujiwaraChoki/supoclip/pull/394))
- **Fixed:** A subscriber-only or private VOD, and a VOD that is blocked in our regions, is reported as such instead of a generic "try again later". ([#394](https://github.com/FujiwaraChoki/supoclip/pull/394))
- **Fixed:** Age-restricted YouTube videos are now turned down when you submit them, with a note to download the video and upload the file instead. Before, they failed after a long wait with a message to retry, which couldn't work. No minutes are used. ([#391](https://github.com/FujiwaraChoki/supoclip/pull/391))

## 2026-11-12

- **Fixed:** Opening several clips in the studio at once no longer leaves one of them shorter than the clip. If the whole source can't be fetched, the studio says so instead of opening part of it. A clip that already opened short shows the problem and offers to rebuild its editing copy; your earlier draft stays downloadable. ([#379](https://github.com/FujiwaraChoki/supoclip/pull/379))
- **Fixed:** The studio opens a clip with the framing it was generated with, including face tracking and the blurred full-frame fit, instead of a centred crop. ([#379](https://github.com/FujiwaraChoki/supoclip/pull/379))
- **Fixed:** The studio no longer fills your browser's storage. It keeps a small copy of unsaved changes and a short undo history for your last few clips, and removes a generation's copies when you delete it. If storage does fill up, the message explains that your edits still save to your account, and ⋯ → Browser backups shows what is stored and frees what's already saved. ([#379](https://github.com/FujiwaraChoki/supoclip/pull/379))
- **Fixed:** When you queue several videos, they now start in the order you submitted them, and the next one starts as soon as the previous one finishes. Before, a video submitted earlier could keep waiting while later ones went ahead. ([#378](https://github.com/FujiwaraChoki/supoclip/pull/378))
- **Under the hood:** Media playback, downloads and uploads can prefer the independent storage replica to reduce transfer costs, while keeping the other provider as a backup. ([#376](https://github.com/FujiwaraChoki/supoclip/pull/376))

- **Improved:** When you connect claude.ai, ChatGPT or another app and your email isn't verified yet, the approval page sends the verification email itself, and the link brings you straight back to approve. Connection requests now stay open for 30 minutes. ([#375](https://github.com/FujiwaraChoki/supoclip/pull/375))
- **Under the hood:** We now measure the main steps from sign-up to a first video, a subscription and later renewals. Only the kind of step is recorded, never your links, files, instructions or captions. ([#370](https://github.com/FujiwaraChoki/supoclip/pull/370))
- **New:** Connect SupoClip to claude.ai, ChatGPT and other apps with custom connectors: add `https://mcp.supoclip.com/mcp`, sign in, and allow access. No key to copy. Each connection gets its own API key, listed in Settings → Agents & API, where you can revoke it to disconnect. ([#372](https://github.com/FujiwaraChoki/supoclip/pull/372))
- **Fixed:** The time left on a generation now includes downloading the chosen moments and rendering each clip, so it no longer says "less than a minute" while several minutes remain. ([#371](https://github.com/FujiwaraChoki/supoclip/pull/371))
- **Fixed:** The SupoClip MCP server at `mcp.supoclip.com` now works with clients that use the current MCP connection type, as well as older SSE clients, including ones already set up with the old address. When a connection fails, the error says what is missing, such as an API key or a placeholder that wasn't replaced. ([#368](https://github.com/FujiwaraChoki/supoclip/pull/368))
- **Improved:** Settings → Agents & API shows ready-to-copy setup for Claude Code, Cursor, Claude Desktop and a local server, with your new key filled in. ([#368](https://github.com/FujiwaraChoki/supoclip/pull/368))
- **Improved:** When an agent tries to make clips on an account without a paid plan or without minutes left, it gets a plain explanation and a link to choose a plan instead of a raw error. ([#368](https://github.com/FujiwaraChoki/supoclip/pull/368))
- **Under the hood:** Billing can keep existing subscriptions with their current payment account while preparing a new account, with separate payment recovery and refund handling. ([#367](https://github.com/FujiwaraChoki/supoclip/pull/367))

## 2026-11-10

- **Fixed:** With reduced motion enabled, the homepage and sign-in and sign-up forms now keep their contents as the page becomes interactive. ([#358](https://github.com/FujiwaraChoki/supoclip/pull/358))

- **Improved:** A studio export or clip preparation whose server stops unexpectedly is now retried or shown as failed within a few minutes, instead of staying in progress. ([#359](https://github.com/FujiwaraChoki/supoclip/pull/359))
- **Under the hood:** Video rendering can run on additional servers. Studio drafts and exports are kept in the database, and uploads, fonts and finished videos are shared through storage instead of one server's disk. ([#359](https://github.com/FujiwaraChoki/supoclip/pull/359))
- **Fixed:** When we can't verify a YouTube, Twitch or Kick video's length, the message explains that the stream may still be live and suggests using the completed recording. For YouTube, we check a second source for the length. If that check confirms a region restriction, we suggest uploading the video file. ([#356](https://github.com/FujiwaraChoki/supoclip/pull/356))
- **Fixed:** Submitting a video that is already queued or processing opens that generation instead of starting a second one. ([#354](https://github.com/FujiwaraChoki/supoclip/pull/354))
- **Under the hood:** Each account renders one video at a time by default, maintenance jobs run on their own worker, and a long queue wait is reported to error tracking. ([#354](https://github.com/FujiwaraChoki/supoclip/pull/354))

## 2026-11-08

- **Fixed:** Retrying a generation after a dropped connection no longer creates and charges a second one, and a video upload whose final step lost its answer no longer has to be sent again. ([#349](https://github.com/FujiwaraChoki/supoclip/pull/349))
- **Fixed:** Uploading a video from the iPhone app no longer fails when sending the file takes longer than five minutes. ([#348](https://github.com/FujiwaraChoki/supoclip/pull/348))

## 2026-11-07

- **Fixed:** TikTok publishing is paused for now, with a short note in Social settings, while an issue with TikTok is fixed. ([#343](https://github.com/FujiwaraChoki/supoclip/pull/343))

## 2026-11-06

- **Fixed:** When YouTube audio comes through the backup download route, the video's length is read correctly, so clips from its last minutes are no longer dropped. ([#333](https://github.com/FujiwaraChoki/supoclip/pull/333))
- **Under the hood:** New features can be switched on for the web and iPhone apps separately, without an update. ([#340](https://github.com/FujiwaraChoki/supoclip/pull/340))

## 2026-11-05

- **Fixed:** The homepage shows TikTok publishing and scheduling as available alongside YouTube, with updated pricing details and FAQ answers. Instagram remains marked as coming soon. ([#339](https://github.com/FujiwaraChoki/supoclip/pull/339))
- **Improved:** Generations show a short, varied notice when a video takes longer than usual. The notice survives a page refresh, replaces the time estimate during delays, and clears when processing continues. ([#336](https://github.com/FujiwaraChoki/supoclip/pull/336))
- **Improved:** Pro includes 10 AI edits per month and Creator includes 100. The editor shows the remaining allowance and reset date, and failed requests restore the edit. ([#335](https://github.com/FujiwaraChoki/supoclip/pull/335))
- **New:** A dedicated FAQ lists every supported spoken language and regional variant, with search and answers about language detection, captions, translation limits, and video processing. It is available in all six interface languages and linked from the homepage and footer. ([#334](https://github.com/FujiwaraChoki/supoclip/pull/334))
- **Under the hood:** Preview deployments use an upload timeout within the hosting platform's supported limit. ([#334](https://github.com/FujiwaraChoki/supoclip/pull/334))
- **Fixed:** Clips stitched together after cutting pauses no longer risk a frozen picture while the audio keeps playing. ([#333](https://github.com/FujiwaraChoki/supoclip/pull/333))
- **Under the hood:** Groundwork for new ways to turn a video into clips, not yet available to everyone. ([#333](https://github.com/FujiwaraChoki/supoclip/pull/333))
- **Improved:** The create screen keeps length, captions, framing, cleanup, and B-roll in one Settings menu, so the composer stays on one line. ([#337](https://github.com/FujiwaraChoki/supoclip/pull/337))
- **Improved:** The create screen remembers your captions, framing, cleanup, B-roll, length, and other settings on your account, and Settings has a one-click reset. Topics, instructions, and part counts still start fresh for each video. ([#337](https://github.com/FujiwaraChoki/supoclip/pull/337))
- **New:** A short, skippable tour walks you through new features once, on the real page, so you can find them without reading release notes. ([#337](https://github.com/FujiwaraChoki/supoclip/pull/337))
- **Fixed:** Long Chinese, Japanese, and Korean titles stay inside the frame instead of running off both edges. ([#337](https://github.com/FujiwaraChoki/supoclip/pull/337))
- **Fixed:** Clips no longer carry chapter markers or extra data tracks from an uploaded MKV file. ([#337](https://github.com/FujiwaraChoki/supoclip/pull/337))
- **Fixed:** Failed generations no longer show file paths or technical processing errors. ([#337](https://github.com/FujiwaraChoki/supoclip/pull/337))
- **Under the hood:** Updated sign-in, video-processing, and developer tools to address published security vulnerabilities. ([#338](https://github.com/FujiwaraChoki/supoclip/pull/338))

## 2026-11-03

- **Fixed:** YouTube videos blocked in the downloader's region can retry from a supported region while keeping saved transcripts and other download options available. Generation and editing explain any remaining regional restriction and suggest uploading the file or choosing another source. ([#332](https://github.com/FujiwaraChoki/supoclip/pull/332))
- **Fixed:** Retrying a failed generation keeps completed clips and your edits, reuses finished transcription and analysis, and generates only the missing clips. Temporary YouTube download failures get a limited automatic retry before falling back. ([#329](https://github.com/FujiwaraChoki/supoclip/pull/329))
- **Improved:** The recovery action is now called “Retry generation” instead of “Resume.” ([#329](https://github.com/FujiwaraChoki/supoclip/pull/329))

## 2026-10-31

- **New:** Download all of a generation's clips at once as a ZIP from the task page. The download starts right away and streams the original files. ([#321](https://github.com/FujiwaraChoki/supoclip/pull/321))
- **Improved:** The footer, terms, and privacy policy now identify the company operating SupoClip. ([#314](https://github.com/FujiwaraChoki/supoclip/pull/314))
- **New:** Switch between a light and dark theme from the sidebar (or the header on mobile). The app starts light and remembers your choice; the website and sign-in pages stay light. ([#312](https://github.com/FujiwaraChoki/supoclip/pull/312))

## 2026-10-29

- **Fixed:** A large video upload finishes once the file is stored, instead of waiting on a copy that can time out. Uploading the same file again reuses it. ([#306](https://github.com/FujiwaraChoki/supoclip/pull/306))

## 2026-10-28

- **Fixed:** When a YouTube download has to fall back to HLS audio, clips stay in the video's original language instead of an automatic dub or an audio-description track. ([#303](https://github.com/FujiwaraChoki/supoclip/pull/303))

## 2026-10-25

- **Fixed:** Deleting a generation no longer restores used video minutes, and every new video has its length verified before minutes are charged. ([#261](https://github.com/FujiwaraChoki/supoclip/pull/261))
- **Fixed:** Upgrading from Pro to Creator takes effect after the upgrade payment succeeds. If that payment is still open or does not go through, you stay on the plan you already paid for. ([#260](https://github.com/FujiwaraChoki/supoclip/pull/260))
- **Fixed:** Downloading a clip in a social format no longer waits on the whole re-encode, so a long export can finish instead of timing out. ([#258](https://github.com/FujiwaraChoki/supoclip/pull/258))
- **Fixed:** Copying an API key, a creator code, or a share link still works when the browser blocks the clipboard. If it cannot copy, the text is selected and a message tells you to copy it yourself. ([#257](https://github.com/FujiwaraChoki/supoclip/pull/257))
- **Under the hood:** A brief server error no longer clears the YouTube download notice or the What's new list, and those checks are not reported as crashes. ([#257](https://github.com/FujiwaraChoki/supoclip/pull/257))

## 2026-10-24

- **Fixed:** A YouTube video whose direct audio link is blocked is retried over HLS before a paid download. ([#250](https://github.com/FujiwaraChoki/supoclip/pull/250))
- **New:** The site is available in Bahasa Indonesia. ([#243](https://github.com/FujiwaraChoki/supoclip/pull/243))
- **Fixed:** Phone videos recorded in portrait no longer fail to render. ([#241](https://github.com/FujiwaraChoki/supoclip/pull/241))
- **Fixed:** Editing a clip keeps a split-screen or stacked layout instead of flattening it back to a single frame. ([#238](https://github.com/FujiwaraChoki/supoclip/pull/238))

## 2026-10-23

- **Improved:** Uploads can be as large as 4 GB. Video above 1080p or 60 fps is scaled down automatically before clipping. ([#220](https://github.com/FujiwaraChoki/supoclip/pull/220))
- **Improved:** Automatic vertical framing keeps more of the scene around the speaker, instead of cropping in on the face alone. ([#236](https://github.com/FujiwaraChoki/supoclip/pull/236))
- **Improved:** Clip analysis on Claude Sonnet uses the model's structured output, so a long video is more likely to come back with a full set of clips. ([ddbc537](https://github.com/FujiwaraChoki/supoclip/commit/ddbc53715c15fdba25d33f6ec4dfc45943b96476))
- **Under the hood:** When you submit a video link, a sanitized copy is written to the logs, including when the job is rejected. ([#235](https://github.com/FujiwaraChoki/supoclip/pull/235))

## 2026-10-22

- **New:** Reaction videos and two people talking over each other can be stacked in the vertical frame. ([#224](https://github.com/FujiwaraChoki/supoclip/pull/224))

## 2026-10-21

- **New:** Hosted plans are billed by hours of source video. Pro is $9.99/month for 10 hours at 720p, Creator is $24.99/month for 25 hours at 1080p, and yearly billing is two months free. Pro subscribers from before this change keep 1080p. ([#216](https://github.com/FujiwaraChoki/supoclip/pull/216))
- **Improved:** Pricing cards spell out how much video a plan includes, and the price stays inside the card. ([#225](https://github.com/FujiwaraChoki/supoclip/pull/225))
- **New:** Paste a Twitch or Kick link — a VOD or a clip — and those sources show up alongside YouTube. ([#227](https://github.com/FujiwaraChoki/supoclip/pull/227), [#228](https://github.com/FujiwaraChoki/supoclip/pull/228))
- **Improved:** Calls and talking-head videos are framed more carefully for a vertical crop. ([#217](https://github.com/FujiwaraChoki/supoclip/pull/217))
- **Fixed:** A clip that rewinds to set up the hook stays within 60 seconds, and a long hook title fits on screen. ([#221](https://github.com/FujiwaraChoki/supoclip/pull/221))
- **New:** The site and app are available in English, Spanish, Portuguese, German, and Chinese. ([#211](https://github.com/FujiwaraChoki/supoclip/pull/211))
- **Under the hood:** YouTube downloads hold up better when several jobs run at once, including through a residential proxy when one is configured. ([#218](https://github.com/FujiwaraChoki/supoclip/pull/218), [#223](https://github.com/FujiwaraChoki/supoclip/pull/223))

## 2026-10-20

- **Fixed:** After you edit a clip, the caption animation and the hook title from the original render stay in place. ([#210](https://github.com/FujiwaraChoki/supoclip/pull/210))

## 2026-10-18

- **Fixed:** The editor keeps karaoke captions from the generated clip, including the font, size, and position. ([#200](https://github.com/FujiwaraChoki/supoclip/pull/200))

## 2026-10-17

- **Under the hood:** YouTube downloads go through yt-dlp or Apify. ([#198](https://github.com/FujiwaraChoki/supoclip/pull/198))

## 2026-10-16

- **New:** Connect YouTube, TikTok, or Instagram to publish a clip and see how those posts perform. ([#98](https://github.com/FujiwaraChoki/supoclip/pull/98))
- **Improved:** The library groups each generation with its original video, and an uploaded file keeps its filename. ([#197](https://github.com/FujiwaraChoki/supoclip/pull/197))
- **New:** A self-hosted install can use its own YouTube download service. ([#196](https://github.com/FujiwaraChoki/supoclip/pull/196))
- **Under the hood:** If the first YouTube download does not check out, SupoClip can try another one within the same limit. ([#195](https://github.com/FujiwaraChoki/supoclip/pull/195))

## 2026-10-15

- **Under the hood:** Clips and uploads are stored durably and removed when you delete them. ([#186](https://github.com/FujiwaraChoki/supoclip/pull/186))

## 2026-10-14

- **Improved:** The generation page shows while a video is still importing, then clears that note once it is ready. ([#189](https://github.com/FujiwaraChoki/supoclip/pull/189), [#190](https://github.com/FujiwaraChoki/supoclip/pull/190))

## 2026-10-13

- **New:** A public status page shows whether SupoClip is up. ([0aab079](https://github.com/FujiwaraChoki/supoclip/commit/0aab079))
- **Fixed:** Closing a video stops the transfer instead of leaving it running. ([#187](https://github.com/FujiwaraChoki/supoclip/pull/187))

## 2026-10-12

- **Fixed:** Caption templates use the real TikTok Sans Bold and THEBOLDFONT, and oversized caption styles are smaller. ([#185](https://github.com/FujiwaraChoki/supoclip/pull/185))

## 2026-10-11

- **New:** Clips open on a short hook, then cut to the sentence where the moment actually starts. ([#174](https://github.com/FujiwaraChoki/supoclip/pull/174))
- **Improved:** Long pauses are tightened so a clip keeps moving. ([#173](https://github.com/FujiwaraChoki/supoclip/pull/173))
- **Improved:** On a wide shot with several people, the crop follows whoever is speaking. ([#175](https://github.com/FujiwaraChoki/supoclip/pull/175))
- **Improved:** A long video is reviewed in sections, then the best moments are ranked together. ([#176](https://github.com/FujiwaraChoki/supoclip/pull/176))
- **Fixed:** Face tracking works again, so a vertical crop can stay on the person. ([#177](https://github.com/FujiwaraChoki/supoclip/pull/177))
- **Improved:** Upscaled vertical crops look sharper. ([#172](https://github.com/FujiwaraChoki/supoclip/pull/172))
- **Improved:** Each video produces at most 10 clips. ([#181](https://github.com/FujiwaraChoki/supoclip/pull/181))
- **New:** The home page and the demo play a new set of podcast clips. ([#182](https://github.com/FujiwaraChoki/supoclip/pull/182))
- **New:** Checkout accepts a creator promo code. ([#183](https://github.com/FujiwaraChoki/supoclip/pull/183))
- **New:** The app can show an announcement from the SupoClip team. ([#179](https://github.com/FujiwaraChoki/supoclip/pull/179))
- **Improved:** The home page includes the Product Hunt badge. ([#184](https://github.com/FujiwaraChoki/supoclip/pull/184))
- **Fixed:** If every clip fails to render, the job is marked failed instead of looking finished. A job that never starts does not use your monthly video allowance. ([#169](https://github.com/FujiwaraChoki/supoclip/pull/169), [#170](https://github.com/FujiwaraChoki/supoclip/pull/170), [#171](https://github.com/FujiwaraChoki/supoclip/pull/171))

## 2026-10-10

- **New:** The creator program is open. Apply, share your code, and your audience gets 20% off for 3 months. Approved creators get Pro. ([#165](https://github.com/FujiwaraChoki/supoclip/pull/165))
- **Improved:** Pricing explains that self-hosting is free, next to the hosted plans. ([#166](https://github.com/FujiwaraChoki/supoclip/pull/166))
- **Improved:** Affiliate is linked from the top of the site and the footer. ([#168](https://github.com/FujiwaraChoki/supoclip/pull/168))

## 2026-10-06

- **Improved:** Captions detect the spoken language, stay lined up with the audio, and use fonts that cover more languages. ([#163](https://github.com/FujiwaraChoki/supoclip/pull/163))

## 2026-10-05

- **New:** A demo page and practical guides cover clipping, self-hosting, and how SupoClip compares with other tools. ([#160](https://github.com/FujiwaraChoki/supoclip/pull/160))

## 2026-10-04

- **Improved:** Upgrade prompts explain what the next plan adds, and you can move from Pro to Creator without starting a new subscription. ([#159](https://github.com/FujiwaraChoki/supoclip/pull/159))

## 2026-10-03

- **New:** You can delete your account from Settings. ([#158](https://github.com/FujiwaraChoki/supoclip/pull/158))
- **New:** If you forget your password, you can reset it by email. ([#157](https://github.com/FujiwaraChoki/supoclip/pull/157))

## 2026-10-02

- **Fixed:** A transcription that stalls gives up instead of waiting forever, and the app can tell when the worker is down. ([#155](https://github.com/FujiwaraChoki/supoclip/pull/155))
- **Under the hood:** Self-hosted installs can build a CPU-only image and keep the sign-in addresses they already use. ([#153](https://github.com/FujiwaraChoki/supoclip/pull/153), [#154](https://github.com/FujiwaraChoki/supoclip/pull/154))
