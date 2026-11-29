# Relay â€” direct video publisher, version 11

One local app prepares your videos, titles, hashtags and covers. It uploads directly to **YouTube Shorts and Instagram Reels** through Google's and Meta's official APIs. **TikTok is manual only**: download a pack and post it yourself.

Upload-Post is no longer used or required. There is no TikTok sign-in, token storage, API client or automatic publishing route.

## Start

On this Windows computer double-click **start.cmd** and open **http://127.0.0.1:8765**. Keep the app running during preparation, upload and Instagram processing. After a restart, run start.cmd again. Run only one instance at a time.

On another Windows computer, install Python 3.13 or newer, [uv](https://docs.astral.sh/uv/getting-started/installation/) and [FFmpeg](https://ffmpeg.org/download.html) with FFprobe on PATH. start.cmd installs Python dependencies using uv. Keep all extracted source files together.

This app is local, not a publicly hosted website. It has no public-site login or multiuser isolation. Do not expose its port to the internet. Hosting requires a separate deployment with HTTPS, authenticated access, secure persistent storage, production serving and configured public OAuth callbacks.

## Schedule a post

When adding a video, choose **Schedule for later** under **When to post**, then select a date and time. This overrides immediate automatic posting for that video. You can also use **Schedule** on an unsubmitted library card, **Reschedule** to change its time, or **Cancel schedule** to keep it without posting. Cancel before editing its details, then schedule it again.

Times use South African Standard Time (SAST, UTC+2) and are stored in UTC. Both scheduling screens offer 8:00 AM, 2:00 PM and 8:00 PM shortcuts that preserve the selected calendar date; the date and time remain editable. Schedules are checked about every 15 seconds. Keep this PC awake and Relay running, with **Enable live posting** on. Switching live posting off pauses schedules. Missed times are submitted when Relay next runs with live posting enabled. Actual visibility can be later because of platform processing; scheduling does not change YouTube's privacy restrictions. Failed or uncertain submissions need attention in the library and are not automatically retried. Schedules and encrypted account connections remain in the original `data` folder; source-only ZIPs exclude them.

## Account setup

Open **Connections & defaults â†’ Account setup guide**, or **http://127.0.0.1:8765/setup**. The full guide is also in **static/setup.html**.

### YouTube

1. Create or choose your own Google Cloud project and enable YouTube Data API v3.
2. Configure the OAuth consent screen. If it is in Testing, add your own account as a test user.
3. Create a **Desktop app** OAuth client for local use and download its JSON file.
4. In Relay, expand One-time Google & Meta app setup, select that file and click Save developer settings.
5. Click Connect YouTube and grant channel-read and upload access on Google's own screen. Select the intended YouTube channel.
6. Verify the channel name and ID shown in Relay. Test connections before enabling posting.

Local callback: `http://127.0.0.1:8765/auth/youtube/callback`. Web-type OAuth clients need this exact registered redirect; hosted clients need their eventual exact HTTPS redirect. Desktop clients use Google's supported loopback flow. Testing-mode OAuth apps may require regular reauthorization; long-term/public use can require Google verification. Upload quotas and visibility remain controlled by Google.

### Instagram

This version uses **Instagram API with Facebook Login**, because that route supports binary video uploads from this computer without publicly hosting the video.

1. Use an Instagram professional account (Business or Creator) linked to a Facebook Page you manage.
2. Create your own Meta developer business app with the Instagram API and Facebook Login for Business use case.
3. Configure these permissions: `pages_show_list`, `pages_read_engagement`, `instagram_basic`, `instagram_content_publish`.
4. Register the exact local callback below in Meta's login settings. Use development/tester roles and accept invitations as required for your own account. Other accounts may need Meta App Review, business verification and Advanced Access.
5. Save your Meta App ID and App Secret in Relay's developer settings. If your Facebook Login for Business configuration provides a configuration ID, save it too. Configure a user-token login flow that grants your managed Pages.
6. Click Connect Instagram and authorize the intended Page on Meta's screen. If more than one eligible Instagram account is returned, choose the intended one in Relay.
7. Test connections. Enable live posting only after the displayed account is correct.

Local callback: `http://127.0.0.1:8765/auth/instagram/callback`. Your Meta configuration must accept the exact callback. If it requires an HTTPS address, configure a supported development HTTPS deployment first; this local server must not simply be opened to the public. Graph API defaults to v27.0, matching Meta's live content-publishing examples checked for this build, and is configurable in the app.

Sign in on Google/Meta, not by giving Relay social account passwords. Developer client secrets are entered locally and saved encrypted. No social account has been connected and no real post has been published during development. Live publishing still needs an account test with your eligible accounts and app permissions.

## Daily workflow

1. Add an MP4 and describe what happens in it. You can provide your own title and hashtags.
2. Set audience/disclosures and YouTube visibility accurately.
3. If automatic mode and live posting are on, the app prepares the video and uploads to the selected connected YouTube/Instagram accounts. Otherwise it stays ready; use Edit details and then Publish.
4. Download **TikTok pack** and manually upload video.mp4 in TikTok. The ZIP includes the original video, cover.jpg, caption.txt, title.txt, hashtags.txt and instructions. No TikTok upload is performed by Relay.

You can deselect both automatic destinations to use Relay entirely for manual packs. Existing library entries retain their destination selection; changing defaults affects new entries. Automatic mode does not retroactively submit older videos. Turning off live posting blocks future work but cannot cancel video uploads or posts already accepted by the platforms.

## Metadata, covers and video requirements

- Input: portrait/square H.264 MP4, AAC audio if audio is present, 3â€“180 seconds, at most 1 GB. Relay preserves the original video. YouTube controls whether it is classified and distributed as a Short.
- New YouTube captions include #shorts #viral plus topic tags. New Instagram captions include #reelsinstagram #explorepage plus up to three topic tags. User-supplied tags override inferred topic tags, while these platform defaults are added automatically. Existing saved captions are unchanged; captions can still be edited.
- Title/caption generation uses your description, topic keywords and optional supplied hashtags. It does not watch the content with AI or claim to identify trending hashtags. Enter important names and context yourself. All generated text can be edited before submission.
- Cover creation samples five video frames, scores contrast/brightness, and makes a portrait JPEG with an editable headline. You can select another time. It is a heuristic starting cover, not semantic scene understanding or face detection.
- YouTube receives a custom-thumbnail request. Channel eligibility and the Shorts surface determine whether/how it is displayed. A thumbnail error never triggers another video upload.
- Instagram uses your selected video frame as its cover. To use the designed JPEG there, provide a **public HTTPS cover-image URL** in Edit details; Meta cannot fetch a JPEG from localhost. Otherwise the generated JPEG remains available for your manual uploads. Public hosting for cover images is not bundled with this local app.
- The TikTok pack includes the designed cover for use where TikTok's app supports it. The app does not claim it can force a custom TikTok cover.

## Recovery and honest statuses

YouTube resumable upload URLs are stored encrypted, separate from public receipts. After an interruption, **Continue / check status** queries the same session before resuming bytes. Once a video ID is known, it reuses that ID and never starts another video upload. Actual returned privacy is displayed as Public, Uploaded private or Uploaded unlisted; a successful private upload is not labeled public.

Instagram container IDs are saved before video transfer. The app checks that same container and waits up to five minutes for processing. If needed, Continue / check status can continue that container later. The final publish intent is saved before the media_publish call. If its response is lost, Relay checks the container and does not blindly publish again. A PUBLISHED container can be confirmed without a recovered public URL; the UI notes that the profile should be checked. Failed or ambiguous containers are not automatically replaced.

Confirmed successful destinations are skipped on continuation. Channel/account IDs are saved so a different signed-in account cannot accidentally receive the continuation. Disconnecting or changing app configuration disables live posting. Token expiry or revoked permission requires reconnecting where automatic renewal is unavailable.

For an unconfirmed creation request with no returned handle, Relay deliberately refuses to create a replacement automatically. Check the platform before replacing the upload. No system can promise exactly-once delivery across an API timeout when the platform provides no idempotency key.

Older Upload-Post library entries are preserved. Unsubmitted entries migrate to direct YouTube/Instagram destinations with automation off. Previously submitted service receipts are kept read-only for recovery; the app does not resend them through direct APIs. Old credential files are not reused. The earlier source ZIP remains a separate earlier version.

## Storage, privacy and costs

All user data stays under **data/** beside the app: imported video, extracted frames, covers, SQLite library, readable receipts and the encrypted direct-credential vault. Back it up privately. Source ZIPs exclude data/, credentials, browser screenshots and generated test files.

Windows encrypts the credential vault with DPAPI for the current Windows user. Processes running as that user can still access it; this is not protection from malware in your account. Non-Windows systems require a persistent `RELAY_SECRET_KEY` Fernet key in the server environment for vault encryption. Keep that key private and backed up; losing it prevents credential recovery.

The app binds to 127.0.0.1, validates local Host/client addresses, rejects cross-origin writes and uses a CSRF token. OAuth uses expiring, single-use state bound to the initiating browser cookie; Google also uses PKCE. Account tokens, client secrets and resumable URLs are excluded from browser state and public receipts. Server access logging excludes callback query strings containing authorization codes.

No publishing middleman or paid AI service is involved. Google/Meta quotas, eligibility and policies apply; hosting or storage chosen later may have fees. You are responsible for rights to footage, audio and other material you publish. See CREDITS.md.

## Tests and source layout

```powershell
uv run --no-project --with-requirements requirements.txt python -m unittest discover -s tests -v
uv run --no-project --with-requirements requirements.txt python app.py
```

29 tests cover browser-bound OAuth, PKCE, encrypted credentials, secret redaction, local access protections, manual TikTok packs, rejecting automatic TikTok, resumable uploads, account identity, thumbnail failure, lost Instagram publish responses, actual YouTube privacy, and the live-posting switch. All network publishing/auth tests use mocked responses. Live uploads remain unverified until your accounts are connected and tested.

- app.py: local dashboard, library, processing workers and manual packs.
- connections.py: Google/Meta OAuth and connection controls.
- publisher.py: direct YouTube and Instagram adapters.
- storage.py: SQLite and encrypted vault.
- content.py: local metadata and covers.
- static/: interface and setup guide.

Immediate posting is supported. Recurring schedules, a watched folder, analytics and public hosting are separate future features.

## Official references

- https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol
- https://developers.google.com/youtube/v3/docs/videos/insert
- https://developers.google.com/youtube/v3/guides/auth/installed-apps
- https://developers.facebook.com/documentation/instagram-platform/content-publishing

API fields and platform rules can change; the direct adapters are isolated for updates.


## Clip Studio (version 4)

Open **Clip Studio** in the sidebar, or `/studio`. This first version is local and review-first:

1. Import a long or short MP4, portrait or landscape, up to 5 GB. The source stays unchanged in `data/studio`.
2. Use **Transcribe locally & suggest** (requires Voyager on PATH), or import an SRT. First local transcription may download a model. No paid/cloud fallback is used. Transcription stops after 10 minutes; import an existing SRT for longer recordings or if setup cannot finish. A real-speech first-run transcription still needs validation on your footage.
3. Review up to five distinct transcript-based candidates. The rule-based ranking looks for questions, reaction/turn words and speech density. It does not see faces, actions or visual jokes, guarantee engagement, or train on feedback. Keep/Reject and notes are saved locally; replacing suggestions preserves prior moments in local history.
4. Preview a cut, edit its start/end in seconds, clip title and fixed horizontal crop position, and save **Keep**. Cuts must be 3–180 seconds; aim for 25–60 seconds when suitable. The opening label does not rewrite speech. Automatic subject tracking, visual AI analysis, silence removal and within-clip jump cuts are not included.
5. Render both 1080×1920 versions: full-screen crop, then uncropped source frame over blur. Captions use the transcript and export as SRT; short caption chunks are timed approximately within each cue. Review words and boundaries. The audio level is preserved with a peak limiter; QC warnings identify loudness outside a broad target range. This is not a mastering pass. Each version has a 10-minute render limit. Jobs run in a separate single-worker pool from publishing; both still share PC resources. Keep Relay open and leave disk space. Interrupted tasks do not silently restart.
6. Preview/download the MP4s. **Send to library** lets you choose YouTube and/or Instagram (or neither), generates the usual captions/cover, and always leaves the clip for review. It does NOT trigger automatic posting, even when automatic mode is on. In the library, review metadata/disclosures, then Publish or Schedule. TikTok remains manual.

Rendering uses Windows FFmpeg Media Foundation H.264 and the locally installed Arial Bold font. No font is redistributed in the source ZIP. Local Voyager media reviews, when available, are saved beside each export; these are technical measurements, not editorial/visual approval. Originals, reviews, feedback, captions and account connections are excluded from source-only ZIPs. Back up your original data folder separately.

Clip Studio accepts source files up to 5 GB (5 × 1024³ bytes). Multipart overhead is allowed separately. Uploads temporarily use two copies on disk; import checks reserve space for both plus 1 GB for exports. Finished videos in the posting library retain their separate 1 GB upload limit.

## Engagement Lab (experimental)

Clip Studio now includes a small trainable local watch-time model. It starts untrained: no fake outcomes or scores are added. After posting, use **Record stats** beside the exact exported version. Enter real views and reported average watch duration in seconds, consistently using the first 24 hours, 72 hours or 7 days. Values are entered manually; this version does not connect analytics APIs or request new OAuth permissions. YouTube Shorts average view duration is conditional on engaged viewers, so the model does not predict swipe-away rate. Keep/Reject decisions are editorial feedback and are not treated as performance labels.

Training targets average watch seconds divided by clip duration (rewatches can exceed one). Separate models are stored per platform and observation window. Seven simple transcript/duration features feed a ridge regression implemented locally with Python's standard library. This does not analyse faces, motion, audio emotion or visual jokes. Start with at least 30 distinct moments from five original sources per platform/window. This minimum is a data gate, not a statistical claim that the data is sufficient. All variants from a source stay in the same train/test group. The model must beat the training-set mean on held-out sources before **Reorder suggestions with trained model** becomes available. The held-out error and baseline error are shown. Small samples and repeated model testing can still overfit; keep reviewing predictions.

Predictions are watch-ratio estimates, not viral probabilities or expected view counts. The model reorders the current candidate list when explicitly requested; it does not invent new moments or automatically publish. Recording or correcting results invalidates the corresponding model until retraining. Re-renders replace a moment/version/platform/window observation instead of increasing the distinct-moment count. Source feature snapshots are saved with new exports. Existing clips without a render/source link cannot be entered through this interface yet. Training uses no paid service and does not require a GPU. Results and models are in the original SQLite data file and excluded from source-only ZIPs.

Metric reference: https://support.google.com/youtube/answer/9313698 and https://developers.google.com/youtube/analytics/metrics

## Account and video analytics

Open **Analytics** (`/analytics`) from the sidebar. Separate YouTube and Instagram tabs show the currently connected account and videos posted through Relay with a matching saved account ID. This is not a complete channel/account import. Click **Refresh stats** for read-only background updates. No video is uploaded, published or modified. YouTube uses existing read permission for cumulative views, likes and comments, plus actual privacy status. Instagram uses the existing connection for likes/comments; views, reach, shares, saves and watch time require an additional Insights integration that is not configured yet. YouTube watch time/retention likewise needs a separate Analytics connection.

Missing/hidden figures display as unavailable, not zero. Each metric total states its coverage; totals cover only the listed Relay videos, not the whole account. Last successful update times are in SAST. A failed refresh preserves the last successful snapshot with a visible stale/error note. Saved snapshots are keyed by platform, account ID and video ID. Switching accounts does not inherit another account's figures. Refreshes use a separate background worker and existing provider quotas; no paid AI calls or new OAuth scopes are requested. Cumulative snapshots are not automatically passed to Engagement Lab as first-24-hour/72-hour/7-day training outcomes.

## Upload quality

Ready-made MP4s are uploaded as their original bytes, without a delivery transcode or resolution/frame-rate reduction in Relay. Clip Studio exports use a high-quality shared 1080×1920 H.264 profile at 16 Mbps, AAC 192 kbps, preserving the source frame rate between 23 and 60 fps (including fractional rates). Rates outside that range are clamped for the shared delivery format; originals remain unchanged. Old exports must be rendered again to use the updated settings. Clip Studio still exports at 1080×1920, including when its source is 4K; it does not restore missing source detail. Original ready-made 4K uploads are not downscaled by Relay. Platform encoding, account restrictions, playback settings and network conditions determine delivered playback quality. YouTube high-resolution processing may finish after lower-resolution playback becomes available.

## Automatic Analytics (separate category)

Open `/automatic-analytics`. It has its own registry of channels, independent from publishing slots. Each platform + channel ID has its own encrypted read-only authorization, enable switch, video records and timestamped observation history. Add more analytics channels through the YouTube or Instagram authorization buttons; this does not replace or disarm existing publishing connections. A publishing account is initially registered for basic read-only counts, but watch time needs the separate analytics grant. An archived channel without its own analytics grant cannot borrow another channel's token.

The collector discovers the newest 50 YouTube uploads or Instagram media items and retains previous video histories. YouTube cumulative counts are separate from watch reports requested for the previous 28 calendar days. YouTube reports use Pacific calendar dates and may omit the most recent days until metrics are processed. Instagram Insights are lifetime snapshots; Reel average watch time is converted from reported milliseconds to seconds while retaining the raw value. Missing metrics remain unavailable. Watch-report timestamps are distinct from basic count update times. Failures preserve prior data and show a connection/permission note. These automatic snapshots do not become exact first-24-hour/72-hour labels and are not automatically merged into the existing platform-level Engagement Lab model. Any future automatic training must maintain channel identity and use a compatible measurement target.

Google setup: enable YouTube Analytics API in the existing Relay project, then grant `youtube.readonly` and `yt-analytics.readonly` using the separate authorization flow. Meta setup: add `instagram_manage_insights` to the developer app/appropriate login configuration and allow the exact callback shown on the Automatic Analytics page. Sign in and approve on the official platform pages. Tokens/client secrets stay in Windows-encrypted `direct-credentials.enc`, not SQLite or browser output. Analytics callbacks are browser-bound with expiring state; YouTube also uses PKCE.

Relay's built-in scheduler collects enabled channels hourly while Relay is running; Voyager does not need to be open. Start normally with `start.cmd` or `python app.py`. The next collection time is saved in SQLite across restarts. On first startup or after an overdue restart, one collection runs; missed hours do not create a backlog. Existing manual collections and scheduled refreshes share the same worker and cannot overlap. A busy collection defers the due timer until that worker is free. The previous Voyager routine has been disabled for this project. No OS service or hosted collector is installed: the computer must be awake, online and running Relay. Pause individual channels with their collection switch. Source ZIPs include the timer code but exclude your data and account connections. `POST /api/automatic-analytics/cancel` cancels cooperatively between requests; cancellation preserves the next scheduled hourly refresh.

Automatic Analytics displays each video's platform thumbnail directly below its title. Thumbnails refresh with metadata collection, load lazily, and use a placeholder if missing or expired. Only HTTPS YouTube/Instagram image CDNs are permitted on this page.

## Automatic posted-video lab

From this feature's first startup onward, each new direct Relay YouTube/Instagram upload with a saved platform video/account ID enrols automatically in **Clip Studio → Engagement Lab → Automatic post reviews**. Existing older uploads are not silently added to this cohort. Post checkpoints save the link immediately; each hourly analytics collection also reconciles saved receipts to recover missed enrolments. Analytics channels, histories, comparisons and automatic models are keyed by platform + account ID. A second post is never created by the lab.

Snapshots freeze the clip's actual metadata, duration and, for new Clip Studio exports, original source/moment/variant identity and transcript-derived features. Clips without source transcripts are tracked and compared but excluded from transcript-feature model training. Private/unverified uploads, insufficient samples, missing durations and unavailable watch reports remain waiting states, not failures or flops. Each post's latest stats continue to update.

The comparison protocol captures the first qualifying observation at age 7–9 days, with at least 100 measured plays, fresh counts/watch data observed during that window, and verified public visibility. YouTube uses report engaged views (or report views if unavailable), not mismatched lifetime views, for its watch sample gate. Instagram uses its reported views. These are pilot review rules, not proof of statistical reliability. Provider latency and calendar/lifetime semantics still apply: the snapshot is NOT labelled as an exact first-7-day report. If this window is missed, stats remain tracked but a comparable training outcome is not fabricated. Captured outcomes are immutable when rolling reports or later lifetime totals change.

At least five distinct source/moment pairs within the same channel are needed for stronger/middle/weaker watch-ratio comparisons. Results explain the measured difference from that channel's median; clip-length and question-opening differences are observational patterns, not causal conclusions. Average watch duration cannot identify the exact moment viewers left. Views remain visible separately; a high-watch clip is not guaranteed to have high reach. Re-renders/variants do not increase the independent moment count.

Automatic per-channel ridge-model training starts only after 30 qualifying transcript-linked moments from five original sources, with source-group holdout validation against an average baseline. An unchanged frozen dataset is not retrained every hour. A model that fails the baseline check stays inactive. Choose the relevant channel and use **Rank moments for this channel** to apply a usable model to future cut candidates. Publishing choices remain yours. The earlier manual-statistics lab is retained under a collapsed separate dataset and is not mixed into automatic training.

All enrolments, comparisons and model snapshots are local SQLite records and survive restarts; original source ZIPs exclude this private data. Collection uses Relay's built-in hourly Automatic Analytics timer. No paid AI generation, new platform permissions, automatic content edits or publishing actions are introduced by this bridge.

## Campaign discovery

Open **Campaigns** in the sidebar (`/campaigns`) to browse Content Rewards' public clipping directory. Search titles/organizers and filter by supported platform. Cards show advertised rates (including rate ranges or pool wording), source budget progress and listed age, which is not a deadline. Details load the public description, acceptance status when recognized, platform payout fields and public page text. Requirements/reference files hidden until joining remain locked; Relay does not authenticate, join campaigns, fetch private files, submit posts or handle payouts.

Listing snapshots are cached in SQLite for 15 minutes, public detail snapshots for one hour. Refresh is limited to once per minute. Failed/changed-page refreshes preserve the prior snapshot with its original timestamp and a visible stale warning. The currently public page may expose fewer campaigns than the full directory. Check the original campaign for current acceptance, budget, eligibility and complete requirements before editing or posting. The reader uses public HTML and may need maintenance if Content Rewards changes its markup; it is not an official API integration. Campaign cache is excluded from source archives with the rest of private `data/`.

Campaign cards use their public campaign thumbnail as a full-card background with a dark readability overlay. The details view shows the image separately. Only HTTPS crusercontent.com images are allowed; missing/failed images fall back to black.

## Campaign-aware Clip Studio
Open Campaigns, view a campaign, then choose Use campaign in Clip Studio. Select the campaign before dropping an MP4 into the import dialog. Relay snapshots the public description and owner-pasted rules per source. Optional local-only transcription runs after inspection (10-minute limit); importing an SRT also uses the attached brief. Topic word matches guide suggestions, and explicit supported seconds/caption/full-frame rules constrain exports. Other wording remains a manual review checklist; this is not visual or semantic compliance verification. Locked requirements must be copied by the owner after joining. No paid fallback or automatic posting.
Existing sources can attach/refresh a campaign. Existing reviewed moments and exports are preserved; save the transcript again to regenerate suggestions. Export snapshots retain the exact attached brief, and library provenance carries it forward. Rules changes do not relabel old exports. Campaigns and accounts remain separate from channel training and analytics.

## SquidSwift handoff
When SquidSwift is installed for this Windows user in LocalAppData/Programs/SquidSwift, completed Clip Studio exports offer Edit in SquidSwift. The local CSRF-protected endpoint accepts only an existing ready crop/fit export and calls swiftframe.exe --maximized MEDIA_FILE, as documented by the installed 0.67.0 --help. No --insert, arbitrary commands, external services, paid processing, publishing or automatic edit-back import. Export a new MP4 from SquidSwift and import it into the Relay video library. This ordinary re-import remains metadata-only for training; it is not silently linked to the original transcript or campaign. Existing originals, exports and accounts stay in place. No remote-control API was verified.

## Relay Editor workspace
Clip Studio's Edit clip opens a dedicated local editing workspace with a source/moment bin, portrait framing preview, inspector and zoomable source-time timeline. Drag IN/OUT handles, use arrow keys, set boundaries at the playhead, or enter numeric times. Save review persists boundaries, crop position, caption size (24–80), position (15–85%) and white/yellow text. Existing campaign constraints still apply at render. Caption sample text is only a style preview; edit actual words using the transcript. Full-frame preview uses contain; final export adds the existing blurred background. This is Relay's own implementation inspired by desktop-editor workflows, not SquidSwift embedded or its source/assets. No multi-track composition, transitions or automatic visual compliance is claimed.

## Post-transcription sound effects
The Sound effects section in Clip Studio offers the local Myinstants meme bank, effect auditions, approximate cue previews, timing/length/volume fields and saved per-moment cues. New transcript suggestions include sparse tentative effect cues based on dialogue keywords; existing moments can use Suggest placements. No visual reaction or exact reference-effect identity is claimed. Render's Include sound effects option opts into the saved cue list; effects are normalised, delayed exactly in FFmpeg, faded out, and ducked under the original speech. Audio limiting remains in place. Explicit campaign no-SFX rules block additions. Source/campaign/exports and publishing stay separate. Render folders retain SOUND-CREDITS.json; downloaded asset licences remain unknown.
The two TikTok examples were acquired only as creative references. Hosted analyses were refused by FAL for low balance with zero charges. Local waveform matching was inconclusive and is not used as confirmed reference timing. No automated paid analysis or per-render model call was added.

## Export cancellation and deletion
Review exports shows Cancel render while an export is queued or running, and Delete export for terminal entries. Cancellation signals that render only, terminates the local subprocess started by its worker, and leaves the entry Cancelling until the worker exits. Queued futures can be cancelled before running. Cancelled partial files stay until explicit deletion. Deletion requires CSRF and a terminal export, validates the exact generated export folder within this project before recursive removal, and removes only that export entry and rendered files. Original sources, moments, library copies, posting receipts, accounts and analytics history remain. A restart marks interrupted/cancelling work Interrupted rather than silently resuming.

## Analytics line charts
Video stats and Automatic Analytics have Table / Line chart views with Views, Likes and Comments. Choose one video, a weekly publication cohort (Monday to Monday in SAST), a monthly publication cohort or all saved videos for the selected account/channel. History range is independently 7/30/90 days or all stored history. Charts plot actual cumulative snapshots; cohort totals use each member's last observed count as of that point. Missing member counts cause gaps, never zeroes; provider corrections can decrease the line. No exact daily/weekly views, first-day labels or causal/training claims are inferred. Existing automatic histories are read beyond the 100-entry history-dialog limit; no network collection is initiated by charts. Regular analytics now retain successful future observations, seeding only the actual existing last snapshot. Failed attempts do not create a chart point. The source data and all publishing connections stay intact.

## Crop-version zoom cuts
Render offers subtle zoom cuts, enabled by default when campaign directions permit. Relay plans up to six short 10% punch-ins around transcript transitions/emphasis, spacing them at least five seconds apart; sparse/missing transcripts use a gentle fallback. Fixed-size FFmpeg branches switch picture scale without retiming speech, captions or effects. Captions are composed after the zoom. The full-frame variant always stays unzoomed. Campaign full-frame/no-zoom/logo-preservation directions disable zoom cuts on the backend even if a client requests them. Each export snapshots its plan and saves zoom-cuts.json; old exports remain unchanged. No face tracking or automatic claim of safe framing is made.
