"""Allow only short human-facing labels. Never derive a label from conversation text."""
import re
import unicodedata

_PRIVATE = re.compile(
    r'(?i)(?:\b(?:bearer|authorization|cookie|sessionid|api[-_ ]?key|access[-_ ]?key|'
    r'(?:refresh|access|id)[-_ ]?token|token|passwd|password|secret|private[-_ ]?key|'
    r'credentials?|otp)\b|账号密码|密码|口令|密钥|凭据|验证码|令牌|'
    r'\b(?:sk-|ghp_|github_pat_|xox[baprs]-|AKIA)[a-z0-9_-]{6,}|'
    r'[a-z][a-z0-9+.]+://|/(?:Users|home|opt|var|etc|tmp|Volumes|private|usr|Library|Applications)/|~/|[a-z]:[\\/]|\\\\|'
    r'[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<!\d)1[3-9]\d{9}(?!\d)|'
    r'(?<!\d)\d{15,19}(?!\d)|[a-z0-9_+/=-]{36,}|<[^<>]*>|'
    r'(?:^|\s)(?:ssh|curl|wget|export|sudo)\s|^\s*(?:\{|#\s*AGENTS\.md|---|[\[$]>))'
)

def label(value, limit=64):
    if not isinstance(value, str) or not value.strip() or len(value)>300:
        return ''
    raw=unicodedata.normalize('NFKC',value)
    if any(c in raw for c in '\r\n\0') or _PRIVATE.search(raw):
        return ''
    text=' '.join(''.join(c for c in raw if unicodedata.category(c) not in ('Cc','Cf')).split())
    if _PRIVATE.search(text):
        return ''
    return text if len(text)<=limit else text[:limit-1].rstrip()+'…'
