# Daily Hindi devotional 3D shorts → Telegram / WhatsApp

Every day this pipeline makes three vertical (9:16), fast-paced, realistic cinematic 3D shorts of about 50–55 seconds in Hindi, with a new shot every 3–5 seconds. The stories come from Hanuman ji, Shri Krishna and the Bhagavad Gita, Mahadev, Shri Hari Vishnu and his avatars, Mata Parvati and the Devi, Ganesh ji, Karna and Arjuna. It sends each finished video to your Telegram (or WhatsApp, or both) at **15:00, 17:00 and 19:00 IST**, ready to upload as a YouTube Short or an Instagram Reel.

Everything runs in GitHub Actions, so your computer does not need to be on.

```
Video 1: made from 13:37 IST, sent at 15:00 IST.  Video 2: 15:37 → 17:00.  Video 3: 17:37 → 19:00.
For each video:
  start    the outside clock (cron-job.org; GitHub's own schedule as a backup) starts the run for that slot
           1. Pick today's story: weekday theme + curated story bank (with its scripture source)
           2. Gemini (free tier) writes the Hindi script and shot list
           3. A second Gemini pass acts as scholar and editor: checks the scripture,
              dignity, iconography and Hindi, and sends it back for fixes (up to 2 rounds)
           4. Each deity gets one canonical reference image (kept, so Hanuman ji
              looks the same every day)
           5. Nano Banana 3 draws each scene in a realistic film-CGI style with those references;
              Gemini vision rejects bad or cartoonish frames
           6. Kling 4.0 animates each scene at 1080p; bad clips fall back to a zoom/pan
              (no usable fal.ai key? steps 4-6 switch to the free route, see below)
           7. ElevenLabs if set up, otherwise Gemini's free Hindi voice, records the narration
           8. ffmpeg edits it: crossfades, burned-in Hindi captions, a gold hook title,
              the shloka on screen, background music ducked under the voice, loudness at -14 LUFS
           9. Stages the video for delivery: a Telegram copy just under 50 MB, and/or the
              WhatsApp upload (under 16 MB) with a 7-day link to the HD master
  -18 min  The "deliver" job starts, waits until the exact time, and sends it to Telegram / WhatsApp
           (if the video is still being made, it waits for it and sends it right after)
```

What you receive:
- **Telegram** (recommended): the video as a file, 1080×1920, just under 50 MB, so it looks the same as the master. Then one message with the YouTube title and description, the Instagram caption with hashtags, and the scripture source, ready to copy.
- **WhatsApp**: the video (under 16 MB, visibly softer), the YouTube title, the Instagram caption with hashtags, and a link to the HD master.

Every video is the complete story (about 50–55 seconds, every scene animated). Each run also saves everything in `output/<date>/slot<1|2|3>/`:
- `final_master.mp4`: full-quality HD master
- `final_telegram.mp4`: copy just under 50 MB for Telegram (only when Telegram is set up)
- `final_whatsapp.mp4`: copy under 16 MB
- `post.txt`: YouTube title and description, Instagram caption with hashtags, and the scripture source, ready to copy

If neither Telegram nor WhatsApp is set up, the video simply stays there.

The stories keep changing. Each weekday has its deities (`config.yaml → themes`), and the same deity is avoided two days in a row. No story repeats until every story in the bank (103 today) has been told: when a weekday's deities have no untold story left, an untold story of another deity is chosen.

---

## Cost per day (approximate, December 2026; check each provider's current pricing)

| Item | Default setting | ≈ per day |
|---|---|---|
| Gemini free tier: script, scholarly review, 20–35 image checks | `llm.provider: gemini` | $0 |
| Scene images, Nano Banana 3 at 2K (billed by tokens, about $0.05–0.15 each; 10–14 scenes, character portraits and retries) | `images.model` | $1–3 |
| Animation, Kling 4.0 at 1080p ($0.235/s, exact clip lengths, about 50–57 s) | `motion.mode: ai` | $12–14 |
| Background music, Lyria 2 (only when `assets/music/` is empty) | `music.source: auto` | $0.10 |
| Hindi voice: ElevenLabs if its key is set (~1,000 characters/day), otherwise Gemini's free voice | `voice.providers` | $0, or an ElevenLabs subscription |
| WhatsApp template message | | under ₹1 |
| **Total with full AI animation** | | **≈ $14–17 (≈ ₹1,200–1,450)** |

The models were chosen for quality as of December 2026: Kling 4.0 ranks #3 of 52 image-to-video models and Nano Banana 3 ranks #5 for image editing with references on the [Arena leaderboards](https://arena.ai/leaderboard/image-to-video). Each run's `manifest.json` records the fal spend: exact for images, and calculated from clip length for video.

Ways to spend less (edit `config.yaml`):
- `motion.max_ai_scenes: 8`: Kling 4.0 animates the eight scenes with characters, and the rest get a cinematic zoom/pan. About $11–12/day.
- The previous video model, Kling v3 Pro (half the price per second, clearly lower ranked): see the comment above `motion.model` in `config.yaml`. About $8–9/day.
- `motion.max_ai_scenes: 6`: animate the six most important scenes and use a cinematic zoom/pan on the rest. About $9/day.
- `motion.mode: kenburns`: no AI animation, only zoom/pan on the 3D stills. About $1.50–3/day.
- Leave out the ElevenLabs keys: the free Gemini voice (`Charon`) narrates instead.

To use Claude instead of Gemini for the writing, review and image checks, set `llm.provider: claude` and add `ANTHROPIC_API_KEY` (about $0.80–1.50/day).

### Rule: fal.ai when it can be used, otherwise the free route

The pipeline picks the route by itself on every run:

| Situation | Images | Animation | Music |
|---|---|---|---|
| `FAL_KEY` is set and the account has credit | Nano Banana 3 (best) | Kling 4.0 at 1080p | Lyria 2 |
| No `FAL_KEY`, or fal.ai says "no credit" / "key rejected" | FLUX.2 klein on Cloudflare Workers AI (free) | cinematic camera move (zoom/pan) on each still | synthesised tanpura |

- If fal.ai runs out of credit part-way, everything already made with fal.ai is kept and only the remaining scenes use the free route. The log says so, and `manifest.json → visuals` records which route made the video.
- No service offers free AI video animation, so the free route animates with camera moves. Expect a clear step down in quality from Kling 4.0; for the best result keep credit on fal.ai.
- The Cloudflare free tier allows about 60 images a day at this size, which is enough for one video with retries. It resets at 05:30 IST.
- Approved deity looks from the free route are saved too, so characters stay the same from day to day. When fal.ai has credit again, each saved free look is re-rendered once with Nano Banana 3 from itself: the same face, in better quality.
- The script, review, image checks and voice are free (Gemini) on both routes.

### Same characters in every scene and every video

- Each character gets one reference portrait. Once it passes the image check, it is saved in `assets/characters/` and used in every later video.
- For every scene, a close-up of the character's face, crown and complexion is cut from the portrait and sent first, so the identity survives even when a model takes only small reference images. The full figure follows, for the costume.
- The image check sees those close-ups too, and rejects a scene where Rama or Hanuman ji is not recognisably the same: a different face, a different shade of skin or fur, or a different crown or costume.
- Clothing stays the same unless the story needs a change in a scene: exile bark-cloth, battle armour, a disguise. The script marks those scenes (`attire_changes`). There the character keeps the same face, and only the listed clothes change.
- **To use your own picture for a character:** put it in `assets/characters/` named after the character's id (`hanuman`, `rama`, `krishna`…; ids are in `content/iconography.yaml`). Any case and JPG, PNG, WebP or AVIF work; it becomes `<id>.jpg`. A picture you placed or replaced is never changed by the pipeline. Then update that character's `description` in `content/iconography.yaml` to match the picture, because scene prompts and the image check use both. A clear, sharp picture with the face fully visible works best. Use pictures you have the right to use.

---

## One-time setup

### 1. API keys

| Secret | Where to get it |
|---|---|
| `GEMINI_API_KEY` | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) → **Create API key**. Free; no billing needed |
| `FAL_KEY` | [fal.ai/dashboard/keys](https://fal.ai/dashboard/keys); add credit at [fal.ai/dashboard/billing](https://fal.ai/dashboard/billing). Best quality |
| `CLOUDFLARE_ACCOUNT_ID` | Free route only (optional). Free account at [dash.cloudflare.com](https://dash.cloudflare.com/sign-up). The Account ID is on the account home page (⋯ menu next to the account name → **Copy account ID**) and on **AI → Workers AI** |
| `CLOUDFLARE_API_TOKEN` | Free route only (optional). [dash.cloudflare.com/profile/api-tokens](https://dash.cloudflare.com/profile/api-tokens) → **Create Token** → template **Workers AI** → **Use template** → **Continue to summary** → **Create Token**. Copy it right away; it is shown once |
| `ELEVENLABS_API_KEY` | [elevenlabs.io](https://elevenlabs.io) → Settings → API keys |
| `ELEVENLABS_VOICE_ID` | ElevenLabs → Voices → Voice Library: search "Hindi storyteller" or "Hindi narrator", add a deep, calm male voice, then copy its Voice ID |

About the free Gemini tier:
- Each model has its own daily limit. When one model's limit runs out, or Google renames a model, the pipeline moves to the next model in `llm.gemini.script_models` / `qa_models`. A day needs about 6 script calls and 20–35 image checks.
- Your project's actual limits are shown in AI Studio (Dashboard → Rate limits). If image checks keep running out, the video is still made, but some images go unchecked; the log says so.
- On the free tier Google may use what is sent to improve its products. Here that is only the public devotional stories and the generated images, nothing personal.

### 2. Telegram (recommended: free, full quality, about 2 minutes)

1. In Telegram, search for **@BotFather** (blue tick) → send `/newbot` → give it a name (for example `Prabhuleela Videos`) and a username ending in `bot` (for example `prabhuleela_daily_bot`). BotFather replies with a token that looks like `123456789:AAF…`. Keep it secret: anyone who has it controls the bot.
2. Open `.env` in this folder and paste the token after `TELEGRAM_BOT_TOKEN=` (no spaces, no quotes). Leave `TELEGRAM_CHAT_ID=` empty.
3. Open your new bot in Telegram (BotFather sends its `t.me/…` link) and press **Start**.
4. Run `python -m pipeline telegram-setup`. It checks the token, finds your chat, saves its id to `.env` as `TELEGRAM_CHAT_ID`, and sends you "✅ … Telegram is connected".
5. Optional: `python -m pipeline deliver --now` sends the video that is waiting right now (add `--slot 2` or `--slot 3` for the other videos).

For GitHub (step 4), add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` as secrets. Copy both values from your `.env`.

About quality and size:
- The video is sent as a file (`telegram.send_as: document`), so Telegram stores and delivers it byte for byte, without recompressing. On the phone, open it and choose **Save to Gallery** (Android) or **Save Video** (iPhone), then upload it to YouTube or Instagram.
- Bots may send files up to 50 MB. A master under 49 MB is sent unchanged; a bigger one (usually 50–60 MB for 52 seconds) is re-encoded once to just under 50 MB at about 7.5 Mbit/s. Compared with the master on 19 Dec 2026, the copy scored SSIM 0.992 (looks identical); the WhatsApp copy scored 0.978.
- To send the master byte for byte, up to 2000 MB, you need your own [Local Bot API server](https://github.com/tdlib/telegram-bot-api), always online. Set `TELEGRAM_API_URL` to it and `telegram.max_upload_mb: 2000`. It can't run inside GitHub Actions, and the difference isn't visible, so it isn't recommended.
- `telegram.send_as: video` makes it play inside the chat instead of arriving as a file.

When both Telegram and WhatsApp are set up, the video goes to both. If one fails, the other is still sent, and a re-run retries only the one that failed.

### 3. WhatsApp Cloud API (optional; free test number, sends to your own WhatsApp)

1. Go to [developers.facebook.com](https://developers.facebook.com) → **My Apps → Create app**. Choose the WhatsApp use case ("Connect with customers through WhatsApp") and create or link a Meta Business portfolio.
2. In the app, open **WhatsApp → API Setup**. Meta gives you a free test number.
   - Copy the **Phone number ID** → `WHATSAPP_PHONE_NUMBER_ID`.
   - Under **To**, add your personal WhatsApp number and enter the code you receive. Your number with country code and no `+` (for example `919876543210`) → `WHATSAPP_TO`.
   - Click **Send message** once. You should receive Meta's "hello_world" message.
3. **Create a permanent token.** The token on the API Setup page expires in 24 hours.
   [business.facebook.com](https://business.facebook.com) → **Settings → Users → System users → Add** (role Admin) → **Assign assets**: your app and your WhatsApp account, both with full control → **Generate new token**: select the app, set expiry to *Never*, and tick `whatsapp_business_messaging` and `whatsapp_business_management` → copy → `WHATSAPP_TOKEN`.
4. **Create the message template.** WhatsApp only lets a business start a chat with an approved template.
   WhatsApp Manager → **Message templates → Create template**
   - Category: **Utility** (Meta may change it to Marketing; either works)
   - Name: `daily_katha_video`, Language: **Hindi**
   - Header: **Media → Video**; upload any short MP4 as the sample
   - Body (paste this, and fill in a sample value for each variable when asked):
     ```
     🙏 आज का वीडियो तैयार है!

     शीर्षक: {{1}}

     कैप्शन: {{2}}

     HD वीडियो (7 दिन तक): {{3}}
     ```
   - Submit. Approval usually takes from a few minutes to a few hours.

   If you change the number or order of variables, update `whatsapp.body_params` in `config.yaml` to match.
   Meta may ask you to add a payment method to the WhatsApp account; business-initiated template messages cost a few paise each.

### 4. GitHub

1. Create a repository, private or public (see the note below), and push this folder to it.
2. **Settings → Secrets and variables → Actions → New repository secret**: add the secrets you have: `GEMINI_API_KEY`, `FAL_KEY`, `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (and/or `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_TO`), and optionally `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` (free route), `ELEVENLABS_API_KEY` and `ELEVENLABS_VOICE_ID`.
3. **Settings → Actions → General → Workflow permissions: "Read and write permissions"**. The workflow needs this to commit its daily state: story history, the staged video, and character looks.
4. **See the real quality first (optional, on your computer):** `python -m pipeline preview` renders a sample story (Bal Hanuman and Surya Dev) with real AI 3D art and animation into `output/preview/final_master.mp4`. It needs only `FAL_KEY` in `.env`. The full preview costs about $15; `--clips 3` animates only three scenes (about $5); `--clips 0` uses zoom/pan only (about $1.50–2).
5. **First test:** go to the **Actions** tab → *Daily devotional short* → **Run workflow**, choose `generate-and-send-now`, slot `1` and motion `kenburns` (the cheap test). After about 15–25 minutes the video should arrive on Telegram / WhatsApp. Then run it once with motion `config` to see the full AI animation.

From then on it runs by itself every day. Each run's page also has the HD master and the post text as a downloadable artifact, plus the script, review notes and log. The saved videos work as a queue: before a new one is saved, the oldest are deleted, so the newest 5 are always there (`github.keep_videos`) and a free private repo's 500 MB storage never fills up.

> **Public repository?** Your keys stay hidden: GitHub never shows secrets and blanks them out of the logs. Actions minutes and storage are free. Everything else is visible to anyone: the code, the run logs, the story history and daily scripts in `state/`, and the character pictures in `assets/characters`. Put pictures there only if you made them or have permission to share them. `.gitignore` keeps `.env`, `output/` and any pictures in the main folder out of the repository. GitHub pauses scheduled workflows in a public repository after 60 days without activity. The daily commits should prevent that; if it ever happens, GitHub emails you, and **Enable workflow** in the Actions tab restarts it.
> **GitHub minutes:** a private repo gets 2,000 free Actions minutes a month. Three videos a day use about 120–180 minutes a day, well over that limit, so use a public repository (unlimited minutes; its secrets still stay hidden).
> **Free daily limits:** Cloudflare's free images reset at 05:30 IST and Gemini's free limits at 13:30 IST (12:30 IST from mid-March to early November); video 1 is made from 13:37 IST, right after Gemini's reset (7 minutes past the hour, because GitHub delays or drops scheduled runs at the busy start of each hour). Cloudflare's free 10,000 neurons a day make only about 17 pictures (measured 2026-12-20), so the free route covers about one video a day. One video also uses about 13 voice requests plus 15–35 image checks of Gemini's free requests per model per day.
> **Timing:** GitHub starts its own scheduled jobs late (4–5 hours on 2026-12-20, 7–10 hours on 2026-12-21/22) and sometimes drops them, so the outside clock (step 5) starts the runs on time and GitHub's cron lines are only a backup. Each make run sends its own video at the exact time (straight away if that time has passed). A separate backup send run starts 18 minutes early (14:42, 16:42, 18:42) and sends only if the video wasn't sent yet, so you never get it twice. Automatic runs never make a slot that was already made today and start nothing from 22:00 IST (step 5). The cron lines in the workflow and `pipeline/plan.py` must match; a test checks it.

### 5. Outside clock: start the runs on time (cron-job.org, free, about 10 minutes)

GitHub starts its own scheduled runs hours late (7–10 hours on 2026-12-21/22). [cron-job.org](https://cron-job.org) asks GitHub for a run at the exact time, and GitHub starts such runs within seconds. GitHub's own schedule stays as a backup.

1. **A GitHub key for this one repository.** On GitHub: your picture → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**.
   - Name: `cron-job.org video clock`. Expiration: the longest offered; note the date and make a new key before it.
   - Repository access: **Only select repositories** → this repository.
   - Permissions → Repository permissions → **Actions: Read and write** (GitHub adds Metadata: Read-only by itself). Nothing else.
   - **Generate token** and copy it (it is shown once). Paste it only into cron-job.org, never into a chat or a file in the repository.
2. **Three jobs on cron-job.org.** Sign up (free) → **Dashboard → Create cronjob**:

   | Field | Video 1 | Video 2 | Video 3 |
   |---|---|---|---|
   | Title | `Video 1` | `Video 2` | `Video 3` |
   | Schedule | every day at 13:37 | every day at 15:37 | every day at 17:37 |
   | Request body | `{"ref":"main","inputs":{"action":"outside-clock","slot":"1"}}` | same with `"slot":"2"` | same with `"slot":"3"` |

   The same for all three:
   - URL: `https://api.github.com/repos/<your-user>/<your-repo>/actions/workflows/daily-video.yml/dispatches`
   - Time zone of the job: `Asia/Kolkata`. If you can't set it, use the UTC times 08:07, 10:07 and 12:07.
   - **Advanced → Request method:** `POST`
   - **Advanced → Headers:**
     - `Accept: application/vnd.github+json`
     - `Authorization: Bearer <the key from step 1>`
     - `X-GitHub-Api-Version: 2022-11-28`
     - `Content-Type: application/json`
     - `User-Agent: video-clock`
3. **Check it:** use the job's **Test run**. GitHub should answer `204` (or `200`), and a new run appears in the Actions tab within seconds. A test run is a real run: if that slot's video wasn't made today, it makes it. After 22:00 IST it starts nothing; its plan step then says "too late for today".

What the outside clock's runs do (`pipeline/plan.py`):
- Make the slot's video and send it at 15:00, 17:00 or 19:00 IST.
- If that slot's video for today was already made, by hand or by an earlier run, they don't make it again; if it wasn't sent yet, they send it at its time.
- GitHub's late backup runs follow the same rule. They also start nothing from 22:00 IST, and a run that only arrives after midnight does nothing.
- Your manual runs (**Run workflow** with any other action) are never held back. They always make or send what you asked, straight away.

---

## Run it on your computer (optional)

You need Python 3.10 or newer (3.12 recommended, from python.org) and ffmpeg (`brew install ffmpeg`, or `pip install imageio-ffmpeg`).

```bash
cd 3D-Animated-video
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt imageio-ffmpeg
cp .env.example .env            # fill in your keys

python -m pipeline preview --clips 3        # REAL 3D preview of a sample story (≈ $4) → output/preview/
python -m pipeline smoke                     # free self-test with PLACEHOLDER art (checks ffmpeg/captions/audio only)
python -m unittest discover -s tests         # free: offline tests
python -m pipeline topics                    # list the story bank and last-used dates
python -m pipeline script --topic gita-2-47  # free with Gemini: only writes and reviews a script, prints it
python -m pipeline telegram-setup            # checks the bot token, saves your chat id, sends a test message
python -m pipeline deliver --now             # sends the waiting video to Telegram / WhatsApp right away (--slot 2|3)
python -m pipeline whatsapp-test             # sends Meta's hello_world to check the token and number
python -m pipeline whatsapp-test --video output/smoke-test/final_whatsapp.mp4   # checks your template
python -m pipeline generate --kenburns --no-upload   # full video without AI animation → output/<date>/slot1/
python -m pipeline run                       # full pipeline now, then send to Telegram / WhatsApp immediately
```

If a run stops halfway, run the same command again. Every step reuses the files already in `output/<date>/slot<N>/`, so you don't pay twice. `--slot 2` or `--slot 3` makes the day's second or third video. To make a second, different story for the same date, add `--fresh` (the picker chooses an untold story) or `--topic <id>`. A finished video is never deleted: it moves to `output/<date>/slot<N>_previous_<story>`, and both stories count as told.

---

## Customising

| What | Where |
|---|---|
| Channel name, handle watermark, call to action | `config.yaml → channel` |
| Which deities on which weekday | `config.yaml → themes` |
| Video length, scene count, transitions | `config.yaml → video` |
| Look: `realistic3d` (default: film-like CGI), `cinematic3d` (softer 3D) or `stylized3d` (animated-feature look) | `config.yaml → style.preset` |
| Pace: narration speed, scene length, cut speed | `voice.elevenlabs.speed` / `voice.edge.rate`, `video.words_per_second`, `video.min_scenes`/`max_scenes`, `video.transition_seconds` |
| Animation model, cost cap | `config.yaml → motion` |
| Voice, speed, provider | `config.yaml → voice` |
| Caption font, size, position, colours | `config.yaml → captions` |
| Add or edit stories (with sources) | `content/story_bank.yaml` (core stories) and one file per deity in `content/stories/` (hanuman, krishna, gita, shiva, vishnu, rama, parvati, devi, ganesha, karna, arjuna). Every file is loaded; ids must be unique |
| Festival days (Janmashtami, Shivratri…) | `content/overrides.yaml`: date → story id |
| The religious dignity rules | `content/dharma_guidelines.md` |
| How each deity must look | `content/iconography.yaml`, and the images in `assets/characters/` |
| Fix a word the voice mispronounces | `content/pronunciations.yaml` |
| Your own background music | drop MP3s in `assets/music/` (mood subfolders optional) |

## How authenticity and dignity are protected

1. **Curated sources.** Stories come from `story_bank.yaml` and `content/stories/*.yaml` (861 stories: enough for 3 videos a day for about 8–9 months before any weekday runs out of its own deities, and about 9.5 months before any story repeats). Each has its scripture reference (Valmiki Ramayana, Ramcharitmanas, Mahabharata, Bhagavad Gita, Bhagavata, Shiva Purana, Devi Mahatmya…). Folk and bhakti stories are labelled, and the narration says "मान्यता है…" instead of presenting them as scripture.
2. **A research brief for every story.** Each story's `notes` give the key beats in order (→), the heart and lesson (भाव) and visual and dignity cautions (दृश्य): which version to follow, what to call tradition, and what must never be shown. The writer must follow them and the reviewer treats a breach as a major issue.
3. **Exact shlokas.** Gita topics include the verified Sanskrit text. The pipeline checks character by character that the verse on screen matches it, and the writer is told never to invent or paraphrase a verse.
4. **Two-pass review.** A second AI pass (Gemini by default) acts as a strict Puranic scholar and Hindi editor and grades scripture accuracy, dignity and language. Any critical or major issue sends the script back for revision. If it still fails, the pipeline tries another topic, and if that fails too, nothing is published.
5. **Visual checks.** Every image and sampled video frame is checked for iconography (Krishna and Vishnu blue, Shiva's moon, third eye and snake, Vishnu's four arms…), modesty, no gore, no deformities and no stray text. Rejected images are regenerated; if a scene still fails, it is replaced by a reverent symbolic shot (diya, lotus, temple).
6. **Rules everywhere.** `dharma_guidelines.md` goes to the writer, the reviewer and the image checker: honorifics, no mockery or sectarian ranking, no fear or greed bait, and content suitable for all ages.

Still watch each video before you post it. You are the final reviewer.

## Troubleshooting

| Problem | Fix |
|---|---|
| A video didn't arrive at 15:00, 17:00 or 19:00 | Open the Actions tab. If `generate` failed, open its log (and the `review_round*.json` files in the artifact if the script was rejected), then click **Re-run failed jobs**. It resumes where it stopped. |
| WhatsApp error `132000` (number of parameters) | The template's variable count doesn't match `whatsapp.body_params`. |
| WhatsApp error `132001` (template does not exist) | Template not approved yet, or the name or language differs from `config.yaml`. |
| WhatsApp error `131030` / recipient not allowed | Add your number to the test number's **To** list (API Setup page). |
| WhatsApp error `190` / token expired | Use the permanent system-user token (step 3.3). |
| `Telegram … Unauthorized` | The bot token is wrong. In @BotFather: `/mybots` → your bot → **API Token**, and copy it again. |
| `No message to the bot yet` / `chat not found` | Open your bot in Telegram, press **Start**, then run `python -m pipeline telegram-setup` again. On GitHub, check the `TELEGRAM_CHAT_ID` secret. |
| `bot was blocked by the user` | Open the bot in Telegram and press **Restart**. |
| `No video file for <date> … to send to Telegram` | That video was made before Telegram was set up. Download it from the run's artifact; the next one arrives by itself. |
| The voice mispronounces a word | Add it to `content/pronunciations.yaml`. |
| A deity's look is wrong | Delete `assets/characters/<id>.jpg` (it is regenerated), or put your own picture there (see "Same characters in every scene"). |
| Pipeline fails with `ElevenLabs 401/402` | Out of credits. It automatically switches to the free voice for that day. |
| `no Gemini model could answer … free daily quota used up` | All listed free models hit their daily limit (they reset at midnight US Pacific time: 13:30 IST, or 12:30 IST from mid-March to early November). Re-run later, or add another free model name to `llm.gemini.script_models`. |
| `model not found (renamed or retired?)` | Google renamed a model. Check [aistudio.google.com/docs/models](https://aistudio.google.com/docs/models) and update the names in `config.yaml → llm.gemini`. |
| `Gemini rejected the API key` | Check the `GEMINI_API_KEY` secret (no spaces or quotes). |
| `fal.ai can't be used (no credit)` | Add credit at [fal.ai/dashboard/billing](https://fal.ai/dashboard/billing). Until then the video uses the free route, if Cloudflare is set up. |
| `No image generator available` | fal.ai has no key or credit, and `CLOUDFLARE_ACCOUNT_ID` / `CLOUDFLARE_API_TOKEN` are missing. Add either one. |
| `Cloudflare's free daily image allowance is used up` | It resets at 05:30 IST. Re-run then; finished scenes are kept. |
| Videos arrive hours late or at night | GitHub started its own schedule late. Set up the outside clock (step 5). If it is set up, check its jobs' history on cron-job.org: a `401` means the GitHub key expired or is wrong (make a new one, step 5.1). |
| A run did nothing (`generate` and `deliver` skipped) | Open its `plan` job: the `Why:` line says why, for example "video 1 for today was already made and sent" or "too late for today". Use **Run workflow** to make one anyway. |

## Publishing notes

- YouTube and Instagram label AI-generated content. Follow each platform's disclosure settings when you upload.
- Use only background music you have rights to. The built-in options (Lyria 2 generation and the synthesised tanpura) avoid copyrighted tracks.
- The Hindi caption font is Mukta (SIL Open Font License, `assets/fonts/OFL.txt`).
