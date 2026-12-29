"""WeCom: only current identity, inbox list and unread count. No message details."""
import datetime as dt
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from display_text import label
import imap_mail
from mail_permission import permission_url


_DIR=Path.home()/'Library/Application Support/Work Studio'
_CLI=_DIR/'wecom/node_modules/.bin/wecom-cli'
_FOLDER='收件箱'
_ZONE=dt.timezone(dt.timedelta(hours=8))
_SIZE=30
_login_lock=threading.Lock()
_login=None
_qr=None


class _Problem(Exception):
    """Static displayable messages only. Never expose CLI output to the page."""


class _MailPermission(_Problem):
    def __init__(self,data):
        super().__init__('企业微信已登录，机器人尚未获邮件权限')
        self.code=int(data['errcode'])
        self.url=permission_url(data.get('help_message'))


def _read(*args, deadline):
    left=deadline-time.monotonic()
    if left<=0:
        raise _Problem('查询超时')
    try:
        result=subprocess.run([str(_CLI),*args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,check=False,timeout=left)
        if args[0]=='auth':
            if result.returncode:
                raise _Problem('无法检查企业微信登录状态')
            return result.stdout.decode().strip()
        # A denial is a structured response with a nonzero exit status.
        data=json.loads(result.stdout or result.stderr)
        if args[0]=='mail' and isinstance(data,dict) and str(data.get('errcode')) in ('850002','851008'):
            raise _MailPermission(data)
        if result.returncode:
            raise _Problem('企业微信服务请求失败，请稍后重试')
    except subprocess.TimeoutExpired:
        raise _Problem('查询超时') from None
    except FileNotFoundError:
        raise _Problem('未安装企业微信命令行工具') from None
    except (ValueError,OSError,subprocess.CalledProcessError,RecursionError):
        raise _Problem('企业微信查询失败，请检查账号和邮件权限') from None
    if not isinstance(data,dict) or data.get('errcode',0)!=0 or data.get('success') is False:
        raise _Problem('邮件服务不可用，请检查企业微信权限')
    return data.get('data',data)


def _create_qr():
    global _login
    # WeCom rejects paths outside the user's home and /private/tmp. macOS
    # defaults to /var/folders, so create one private directory inside the app.
    try:
        with tempfile.TemporaryDirectory(dir=_DIR,prefix='connect-') as directory:
            image=Path(directory)/'connect.png'
            _login=subprocess.Popen([str(_CLI),'auth','init','--noninteractive','--no-browser',
                                     '--output-qrcode',str(image)],cwd=_DIR,stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            for _ in range(100):
                if _login.poll() is not None:
                    raise _Problem('企业微信授权程序已退出，请检查网络和客户端后重试。')
                if image.is_file() and not image.is_symlink() and image.stat().st_size<256000:
                    data=image.read_bytes()
                    if data.startswith(b'\x89PNG\r\n\x1a\n') and b'IEND' in data[-12:]:
                        return data
                time.sleep(.1)
            if _login.poll() is None:
                _login.terminate()
                _login.wait(timeout=3)
            raise _Problem('生成二维码超时，请检查网络后重试。')
    except PermissionError:
        raise _Problem('无法写入看板的私有目录，请检查本机目录权限。') from None
    except FileNotFoundError:
        raise _Problem('未找到企业微信工具或看板配置目录，请检查安装。') from None
    except (OSError,subprocess.TimeoutExpired):
        raise _Problem('二维码生成中断，请稍后再试。') from None


def connect():
    """Only a deliberate click in the local app may start official QR sign-in."""
    global _qr
    with _login_lock:
        status=_read('auth','show','--status',deadline=time.monotonic()+4)
        if status=='authorized':
            _qr=None
            return None
        if status!='unauthorized':
            raise _Problem('暂时无法核实企业微信授权状态，请稍后重试。')
        if _login and _login.poll() is None:
            if not _qr:
                raise _Problem('授权程序仍在运行，请稍后重试。')
            return _qr
        _qr=None
        _qr=_create_qr()
        return _qr


def _search(deadline,unread=False):
    query={'folder_names':[_FOLDER],'limit':1 if unread else _SIZE}
    if unread:
        query['only_unread']=True
    data=_read('mail','search','--json',json.dumps(query,ensure_ascii=False),deadline=deadline)
    if not isinstance(data,dict):
        raise _Problem('邮件列表格式异常')
    return data


def _item(message):
    if not isinstance(message,dict) or message.get('folder_name',_FOLDER)!=_FOLDER:
        return None
    read=message.get('is_read')
    if read is True:state,tone,group='已读','muted','read'
    elif read is False:state,tone,group='未读','live','unread'
    else:state,tone,group='状态未知','muted','other'
    try:
        stamp=dt.datetime.strptime(message['send_time'],'%Y-%m-%d %H:%M:%S').replace(tzinfo=_ZONE)
        at=int(stamp.timestamp()*1000)
    except (KeyError,TypeError,ValueError,OverflowError):
        at=None
    title=label(message.get('subject'),58)
    return dict(title=title or '邮件主题已隐藏',state=state,tone=tone,group=group,at=at,
                meta='有提醒' if message.get('is_not_reminder') is False else '')


def _summary(inbox,unread):
    rows=inbox.get('mails',[])
    if not isinstance(rows,list) or ('mails' not in inbox and inbox.get('total_count')!=0):
        raise _Problem('邮件列表暂时不可用')
    items=[entry for entry in map(_item,rows[:_SIZE]) if entry]
    items.sort(key=lambda x:x['at'] or 0,reverse=True)
    total=unread.get('total_count') if unread else None
    reliable=type(total) is int and total>=0 and not unread.get('notice')
    headline=f'{total} 封未读' if reliable else '未读总数未知'
    detail=f'企业微信已连接 · 已列 {len(items)} 封'
    if inbox.get('has_more') or inbox.get('notice') or len(rows)>_SIZE:detail+=' · 还有更多'
    if not reliable:detail+=' · 统计不完整'
    return dict(state='ok' if reliable and len(items)==min(len(rows),_SIZE) else 'partial',
                headline=headline,detail=detail,attention=0,items=items)


def mailbox():
    global _qr
    # Prefer cross-platform IMAP when configured (env / macOS Keychain / 0600 file)
    imap_card = imap_mail.fetch_card()
    if imap_card is not None:
        return imap_card
    imap_meta = imap_mail.public_info()
    try:
        deadline=time.monotonic()+14
        status=_read('auth','show','--status',deadline=deadline)
        if status=='unauthorized':
            waiting=bool(_qr and _login and _login.poll() is None)
            return dict(state='pending',headline='待扫码' if waiting else '未启动',
                        detail='企业微信 · 扫码连接，或使用下方 IMAP 账号密码登录',connect=True,attention=0,items=[],imap=imap_meta)
        if status!='authorized':
            raise _Problem('未能核实企业微信授权状态')
        _qr=None
        expected=json.loads((_DIR/'sources.json').read_bytes())['mail']
        identity=_read('identity','whoami','--json','{}',deadline=deadline)
        context=identity.get('extra_identity_context','')
        if not (isinstance(context,str) and expected['name'] and expected['name'] in context):
            raise _Problem('当前授权身份与看板配置不符')
        # Verify inbox access before requesting an unread total.
        inbox=_search(deadline)
        addresses=[a.get('email','').casefold() for m in inbox.get('mails',[]) if isinstance(m,dict)
                   for a in m.get('receivers',[]) if isinstance(a,dict) and isinstance(a.get('email'),str)]
        if addresses and not (expected['email'].casefold() in addresses
                              or expected['email'].casefold() in context.casefold()
                              or expected['org'] and expected['org'] in context):
            raise _Problem('无法确认公司邮箱归属，已隐藏邮件')
        try:
            unread=_search(deadline,True)
        except _MailPermission:
            raise
        except _Problem:
            unread=None
        card=_summary(inbox,unread)
        card['imap']=imap_meta
        return card
    except _MailPermission as exc:
        admin=exc.code==851008
        card=dict(state='permission',headline='读取被拒' if admin else '待开通邮件权限',
                  detail='企业微信已登录 · 收件箱查询返回 851008' if admin else '企业微信已登录 · 机器人缺少邮件权限',
                  attention=0,items=[],errorCode=exc.code,imap=imap_meta)
        if exc.url:
            card['authorizationUrl']=exc.url
        return card
    except _Problem as exc:
        detail=str(exc)
    except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError):
        detail='无法核实邮箱配置或返回内容'
    return dict(state='error',headline='未连接',detail=detail,items=[],attention=0,imap=imap_meta)
