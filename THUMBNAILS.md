# Automatic library thumbnails

New library uploads automatically try local transcription (three-minute timeout), or reuse a Studio export transcript when available. No paid/cloud transcription fallback is used. Transcription failure falls back to frame-quality selection and is labelled in the library.

Up to twelve transcript-aligned and spread-out frames are compared for exposure, detail and colour. Mostly black/white frames are penalised. This does not recognise faces, expressions or scene meaning and cannot guarantee the best performing thumbnail. Check the result and use Edit details to choose a frame/text manually.

Automatic styling uses mild contrast, colour and sharpening, a lower gradient and short wording already in the transcript. Campaign full-frame and supported no-text/no-filter rules use a plain full-frame cover. Every run creates a new thumbnail directory; previous files remain. Auto thumbnail reruns are restricted to unsubmitted ready clips and never publish.

This creates the library/downloadable cover. Relay attempts the YouTube custom-thumbnail API, but Shorts surfaces may use a video frame. Instagram currently uses the selected frame offset unless a public cover-image URL has been supplied; the styled local JPEG is not automatically hosted. TikTok remains a manual download workflow. Ordinary uploads remain metadata-only for Post Lab model training.

## Thumbnail choices

Automatic generation saves 3–5 fully styled thumbnail options per clip (normally five) using distinct frame times. Edit details shows the choices, identifies the suggested option, and previews a clicked option. Save applies the exact chosen image when its text/frame is unchanged. Changing headline or time builds a new cover version. Existing clips without choices start local generation when Edit details is opened. The dialog keeps other unsaved text while options load; saving is disabled during preparation. Option IDs and file paths are validated against this clip only.
