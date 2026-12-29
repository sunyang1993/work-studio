"""Recognize the official WeCom mail permission page. Do not render CLI help as HTML."""
import re
from urllib.parse import parse_qs, urlsplit


def permission_url(help_text):
    if not isinstance(help_text,str):
        return None
    match=re.search(r'\]\((https://work\.weixin\.qq\.com/ai/aiHelper/authorizationList\?[^)\s]+)\)',help_text)
    if not match:
        return None
    url=match[1]
    if len(url)>1500 or '\\' in url or not url.isascii():
        return None
    parsed=urlsplit(url)
    query=parse_qs(parsed.query,keep_blank_values=True)
    allowed={'from','forceInnerBrowser','aibotid','str_aibotid','type','ww_vw','ww_vh',
             'for_native','bar_style_type','pc_bar_bg','hide_more_btn'}
    if (parsed.fragment or query.get('type')!=['7'] or not query.keys()<=allowed
            or not (query.get('aibotid') or query.get('str_aibotid'))
            or any(len(values)!=1 or not re.fullmatch(r'[\w,.-]{1,180}',values[0]) for values in query.values())):
        return None
    return url
