"""Optional HDR-style color finishing and motion interpolation, before caption compositing."""
import re


def settings(body, plan=None, default_smart_hdr=False):
    text = '\n'.join((plan or {}).get('rules', []))
    blocked = bool(re.search(r'original footage only|no (?:visual alterations|color grading|colour grading)|character alterations|do not change the characters', text, re.I))
    try:
        fps = 30 if int(body.get('fps') or 60) < 60 else 60
    except (TypeError, ValueError):
        fps = 60
    raw_hdr = body.get('smart_hdr')
    if raw_hdr is False:
        want_hdr = False
    elif raw_hdr is True:
        want_hdr = True
    else:
        want_hdr = bool(default_smart_hdr)
    return {
        'fps': fps,
        'optical_flow': body.get('optical_flow') is True and not blocked,
        'smart_hdr': want_hdr and not blocked,
        'hdr_profile': 'lifelike_4k' if (want_hdr and not blocked) else 'off',
        'campaign_skipped': body.get('campaign_skipped') is True or (blocked and (body.get('optical_flow') is True or want_hdr)),
    }


def filters(options):
    result = []
    try:
        fps = 30 if int((options or {}).get('fps') or 60) < 60 else 60
    except (TypeError, ValueError):
        fps = 60
    if options.get('smart_hdr'):
        # Lifelike HDR-enhanced color pipeline:
        # 1) Glossy HDR-style S-curve (deeper shadows, clean highlight pop without clipping)
        # 2) Rich natural contrast & saturation lift
        # 3) Skin-safe vibrance (boosts ambient colors/skies/lighting while protecting faces from turning orange)
        # 4) Contrast Adaptive Sharpening (CAS) for razor-sharp 4K micro-detail without halos
        result += [
            "curves=all='0/0 0.14/0.115 0.50/0.515 0.78/0.835 0.94/0.97 1/1'",
            "eq=contrast=1.08:saturation=1.26:brightness=0.01:gamma=1.03",
            "vibrance=intensity=0.24:rbal=0.92:gbal=1.02:bbal=1.08",
            "cas=0.34",
        ]
    if options.get('optical_flow'):
        result += [f'minterpolate=fps={fps}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:vsbmc=1:scd=fdiff:scd_threshold=10']
    else:
        result += [f'fps={fps}']
    return ','.join(result)
