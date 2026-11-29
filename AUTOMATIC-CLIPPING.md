Automatic campaign clipping
===========================

In Clip Studio, select/upload the campaign footage, attach the campaign and save
its complete rules. The Automatic panel beneath Clipping approach targets five
local drafts per batch. Caption styles rotate through a persistent shared cycle; choose full-frame/crop layout. If fewer than five qualifying moments remain, it reports the shortfall and retains the available drafts.
Full-frame is the default and is forced when the brief prohibits cropping.

The pipeline reuses a transcript or runs Voyager local transcription (600-second
timeout, no paid fallback), selects new campaign-guided moments, then renders
one variant per draft with the current 60 fps/conditional 4K delivery profile.
Captions follow required/forbidden rules. Contextual zooms apply to crop only
when source/campaign policy defaults permit them. Original dialogue/music is
preserved. No uploaded soundtrack, outside sound effects, optical flow or
HDR-style enhancement is automatically added.

Generated exports appear in Review exports with Accept → Video Library and
Decline. Accept asks the owner to watch the full export and confirm editorial
and campaign checks, then imports a draft using the current default platform
selection. It never enables auto-posting, even if ordinary upload auto-posting
is on. Repeated acceptance returns the existing receipt instead of duplicating
the clip. Campaign publishing review is still required separately.

Decline hides the draft and records rejection while retaining original footage,
rendered files and decision history. Subsequent Automatic batches avoid existing
automatic draft regions and kept/rejected selections. Generating fresh manual
suggestions does not erase pending automatic decisions.

Cancel stops the current local process and skips remaining clips; completed
drafts remain reviewable. Closing Relay marks unfinished work interrupted on
the next launch. It does not silently rerun the job. Start a new batch to continue
from unused moments. Each render has the existing 10-minute timeout. The UI
shows the current phase and completed draft count. Long batches can take many
minutes on CPU; no GPU service is leased automatically.

Campaign rules are snapshotted. Changed rules block acceptance until a new draft
is generated under the current brief. Missing/partial briefs fail before work.
Transcript scoring and matching source filenames cannot certify humour, visual
action, approved provenance, good audio, accurate captions, spoilers or platform
eligibility; the owner must review those. Draft generation does not manufacture
watch observations or training labels, follow accounts, publish or edit shared
campaign asset folders.
