# Publishing validation

The publishing implementation uses requests to the official Google YouTube Data API, Meta Graph API and Meta resumable-upload endpoints. It has no Selenium/Playwright browser-publishing path and does not authenticate publishing using account passwords or browser login cookies. Campaign discovery is a separate public-HTML reader, not a publishing mechanism.

Before any new upload/container request, Relay validates that the relevant title/caption is present and within limits, disclosure fields are real booleans, and YouTube visibility is one of public/unlisted/private. YouTube titles exclude angle brackets and allow up to 100 characters; descriptions exclude angle brackets and allow up to 5,000 UTF-8 bytes; tag lists respect the 500-character tag budget. Instagram captions use the existing 2,200-character limit. Invalid metadata stops before token/network/upload initialisation. Existing resumable session checks do not initialise another post.

Edit details now allows the owner to set YouTube visibility, made-for-kids audience, realistic altered/AI content, paid promotion and own-business promotion for Studio exports as well as ordinary uploads. Omitted API-edit fields preserve saved settings. Upload/edit inputs normalise true/false and reject unexpected disclosure values. Campaign hashtags are restored in priority order on save. Source footage, existing posts, OAuth connections and analytics histories are not rewritten.

Relay transmits YouTube selfDeclaredMadeForKids, containsSyntheticMedia and hasPaidProductPlacement. It does not guess these settings from cartoons or campaign names. Existing Meta AI/paid-partnership request fields are not a guarantee that a platform label is displayed: receipt warnings require checking those labels in Instagram when requested. Own-business promotion is saved as owner context, not automatically misrepresented as third-party paid placement. This is an implementation check, not certification that every clip complies with all content, licensing or advertising policies.

Reference: https://developers.google.com/youtube/data/reference/rest/v3/videos . No test publishes a video.
