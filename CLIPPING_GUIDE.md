# Relay clipping direction

These are editorial preferences to test against real channel results, not guaranteed algorithm rules or predicted completion rates. The source transcript remains a faithful record of the footage. No invented hooks, claims, statistics or spoken lines are inserted.

## Applied in clip selection

- Prioritise hook evidence in the opening three seconds. Reward questions, curiosity, surprise, stakes, contrarian wording and specific figures already present in the speech. Penalise greetings and host introductions.
- Tight mode aims around 20 seconds, within complete speech boundaries and campaign constraints. Balanced mode aims around 40 seconds. Targets are preferences, not mandatory cut lengths.
- Loop-friendly mode aims for a shorter complete phrase and reduces the trailing hold. Review whether the end leads naturally into the beginning. It does not cut a word in half or promise a seamless loop.
- Flag transcript gaps for preview. A gap may contain a useful reaction or dramatic pause; it is not proof of dead air. Current exports preserve internal speech timing.
- Preserve campaign subject and supported rules. Empty campaign briefs use ordinary selection. Keep existing reviewed cuts until the owner changes them.

## Available during rendering

- Clean word-reveal captions, optional active-word highlighting, and standard captions. Use word timestamps when available; phrase-only timing remains approximate.
- Sparse, reviewable meme effects with volume controls and dialogue-aware ducking. Explicit campaign no-SFX instructions take priority.
- Optional crop-only 10% punch-ins. With an uploaded song, both zoom edges snap to detected beats after the chosen song offset; without a song they follow selected speech transitions. If no usable song beat positions exist, zooms are skipped with a note. Beat detection is approximate and requires preview, not a guaranteed musical interpretation. No dialogue or caption retiming. Full-frame exports remain unzoomed, and campaign full-frame/no-zoom directions disable punch-ins.
- Portrait crop or full-frame presentation. Sources and saved exports remain separate.

## Requires further editing work

Automatic removal of internal breaths, stutters and pauses, automatic angle changes and B-roll assembly are not implemented by transcript scoring. They need an edit-decision timeline with subtitle and sound-cue retiming, plus review that meaning and comic timing are preserved. A visual change every 2–3 seconds is an optional style choice, not a verified retention threshold. Shorter duration, abrupt endings and repeated playback do not guarantee virality or a doubled watch metric.

## Uploaded soundtrack

After transcription, upload a separate MP3/WAV/M4A/AAC/OGG/FLAC (100 MB, 10 minutes maximum). Choose the song start offset and gain; each clip starts at that offset, and music ducks beneath the original audio. The track must cover the selected cut; no silent looping. Campaign no-music/original-audio-only rules skip added music. Track IDs, detected beats, offset and gain are frozen into each new export; replacing or detaching a track preserves old files and exports. Existing scene transitions are not available; the implemented beat-aligned edit is the crop zoom cut.

## Zoom restraint

Zooms are optional emphasis, not mandatory beat decoration. Animated/cartoon/anime/gameplay/montage/action-sequence content identified by source filenames or campaign descriptions defaults off in the render dialog and API. This is metadata-based, not visual motion detection; an owner may explicitly enable emphasis zooms when useful, while campaign framing prohibitions remain enforced. There are no generic speech-transition or timed fallback zooms. Only sparse transcript emphasis candidates (at most two, eight seconds apart) are considered; a song beat must be within 0.35 seconds of the emphasis to justify a music-aligned zoom. Existing exports remain unchanged.
