"""Provider-directed publishing cooldowns; no guessed remaining-quota counters."""
from datetime import datetime,timedelta,timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo
import time


def retry_delay(headers,default,now=None):
    now=time.time() if now is None else now
    value=headers.get('Retry-After')
    if value:
        try:return max(1,float(value))
        except (ValueError,TypeError):
            try:return max(1,parsedate_to_datetime(value).timestamp()-now)
            except (ValueError,TypeError,OverflowError):pass
    return default


def quota_delay(now=None):
    now=time.time() if now is None else now
    local=datetime.fromtimestamp(now,ZoneInfo('America/Los_Angeles'))
    midnight=datetime.combine(local.date()+timedelta(days=1),datetime.min.time(),tzinfo=local.tzinfo)
    return max(60,midnight.timestamp()-now)


def classify_limit(response,error):
    error=error if isinstance(error,dict) else {}
    if error.get('error_subcode')==2207051:return None
    reasons={e.get('reason') for e in error.get('errors',[]) if isinstance(e,dict)}
    headers=response.headers or {}
    if reasons & {'quotaExceeded','dailyLimitExceeded','dailyLimitExceededUnreg'}:
        return 'project_quota',retry_delay(headers,quota_delay())
    if 'uploadLimitExceeded' in reasons:return 'channel_upload_limit',retry_delay(headers,24*3600)
    if error.get('code') in (4,613):return 'app_rate_limit',retry_delay(headers,15*60)
    if response.status_code==429 or reasons & {'rateLimitExceeded','userRateLimitExceeded','uploadRateLimitExceeded'} or error.get('code') in (4,17,32,613):
        return 'rate_limit',retry_delay(headers,15*60)
    return None
