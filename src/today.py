"""Compact activity samples for the installed Mac edition. Raw lines stay on this machine."""
import datetime as dt
import json
import os
import re
import stat
import time
from pathlib import Path
from display_text import label

ZONE=dt.timezone(dt.timedelta(hours=8))
STEP=600000
DAY=144*STEP
APPS=['Antigravity','Google Chrome','ChatGPT','Orca','飞书','ego lite']
APP_INDEX={name:i for i,name in enumerate(APPS)}
APP_INDEX.update({'Antigravity IDE':0,'Feishu':4,'Lark':4})
ACTIVITY_APPS={0:'antigravity',4:'feishu'}
MAX_LINE=8*1024*1024
HISTORY='Library/Group Containers/2DC432GLL2.com.openai.sky.CUAService/Library/Caches/ComputerUse/Skysight/segments'
ACTIONS={'task_started':'started','task_complete':'finished','turn_aborted':'aborted',
         'user_message':'reply','request_user_input':'ask','user_input_requested':'ask',
         'approval_requested':'ask','user_input_received':'reply','approval_resolved':'reply'}

def now_ms():
    return int(time.time()*1000)

def local_day(epoch):
    return dt.datetime.fromtimestamp(epoch/1000,ZONE).date().isoformat()

def stamp(value):
    if not isinstance(value,str) or len(value)>45:
        return -1
    try:
        value=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
        return int(value.timestamp()*1000) if value.tzinfo else -1
    except (ValueError,OverflowError,OSError):
        return -1

def number_id(s):
    return s[:128] if isinstance(s,str) else ''

def session_uuid(value):
    """Only a canonical session identifier may be offered for explicit copying."""
    if isinstance(value,str) and re.fullmatch(
            r'[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}',value):
        return value
    return None


def _reason(stats,text):
    if text not in stats['reasons']:
        stats['reasons'].append(text)


def record(raw,entry,start):
    if entry['kind']=='ai' and b'"session_meta"' not in raw[:180]:
        if b'"event_msg"' not in raw[:180] and b'"response_item"' not in raw[:180]:
            return
        if not any(mark in raw[:440] for mark in (b'function_call',b'custom_tool_call',b'task_',b'turn_aborted',b'user_',b'approval_',b'"role":"user"',b'"role": "user"')):
            return
    obj=json.loads(raw)
    if not isinstance(obj,dict):
        return
    at=stamp(obj.get('timestamp'))
    if entry['kind']=='mac':
        if start<=at<start+DAY and obj.get('kind'):
            name=(obj.get('app') or {}).get('name')
            entry['rows'].append((at,'mac','',APP_INDEX.get(name,6) if isinstance(name,str) else 6,number_id(obj.get('id')),False))
        return
    p=obj.get('payload') or {}
    if not isinstance(p,dict):
        return
    if obj.get('type')=='session_meta':
        src=p.get('source')
        entry['role']='sub' if isinstance(src,dict) and 'subagent' in src else 'main'
        entry['session']=number_id(p.get('id')) or entry['session']
        worker=src.get('subagent') if isinstance(src,dict) else None
        spawn=worker.get('thread_spawn') if isinstance(worker,dict) else None
        parents={number_id(source.get('parent_thread_id')) for source in (p,spawn) if isinstance(source,dict)}
        parents.discard('')
        entry['parent']=parents.pop() if len(parents)==1 else ''
        entry['exec']=src=='exec'
        entry['agent']=label(p.get('agent_role'),25) or label(p.get('agent_nickname'),25)
        entry['created']=at
        return
    if not start<=at<start+DAY:
        return
    action=None
    k=p.get('type')
    call=False
    if obj.get('type')=='event_msg':
        action=ACTIONS.get(k)
        key=number_id(p.get('turn_id')) if action in ('started','finished','aborted') else ''
    elif obj.get('type')=='response_item':
        key=number_id(p.get('call_id'))
        if k in ('function_call','custom_tool_call'):
            call=True
            name=str(p.get('name','')).rsplit('.',1)[-1]
            action='ask' if name in ('request_user_input','request_user_input_async') else 'tool'
            if key and name=='request_user_input':
                entry['pending'].add(key)
        elif k in ('function_call_output','custom_tool_call_output') and key in entry['pending']:
            entry['pending'].remove(key)
            action='reply'
            key=''
        elif k=='message' and p.get('role')=='user':
            action='reply'
            key=''
    if action:
        entry['rows'].append((at,entry['role'],entry['session'],action,key,call))

class Today:
    def __init__(self,home=None):
        home=Path.home() if home is None else Path(home)
        self.roots={'ai':home/'.codex/sessions','mac':home/HISTORY}
        self.index=home/'.codex/session_index.jsonl'
        self.parts={}
        self.day=None
        self.copy_ids={}

    def _titles(self,ids):
        titles={}
        if self.index.is_symlink():
            return titles
        try:
            with self.index.open('rb') as lines:
                for line in lines:
                    if len(line)>8192:continue
                    try:meta=json.loads(line)
                    except (ValueError,RecursionError):continue
                    if not isinstance(meta,dict) or not isinstance(meta.get('id'),str):continue
                    index=ids.get(meta['id'])
                    if not index:continue
                    title=label(meta.get('thread_name'),52)
                    if title:titles[index]=title
                    else:titles.pop(index,None)
        except OSError:pass
        return titles

    def _read(self,path,kind,start,files):
        try:
            st=path.lstat()
        except FileNotFoundError:
            # A completed empty segment may not have an events file.
            if path not in self.parts and kind=='mac':return
            raise
        if st.st_mtime*1000<start or not stat.S_ISREG(st.st_mode):
            return
        old=self.parts.get(path)
        if old and old['inode']==st.st_ino and st.st_size==old['size'] and st.st_mtime_ns==old['mtime']:
            files[path]=old
            return
        if old and old['inode']==st.st_ino and st.st_size>old['size']:
            # A failed append must not advance the last successful checkpoint.
            part=dict(old,rows=old['rows'].copy(),pending=old['pending'].copy())
        else:
            part=dict(kind=kind,session=path.stem,role='main',inode=st.st_ino,offset=0,rows=[],pending=set(),skips=0)
        with path.open('rb') as stream:
            if os.fstat(stream.fileno()).st_ino!=st.st_ino:
                raise OSError('rotated')
            stream.seek(part['offset'])
            while stream.tell()<st.st_size:
                limit=st.st_size-stream.tell()
                raw=stream.readline(min(MAX_LINE,limit))
                if not raw:raise OSError('truncated')
                if not raw.endswith(b'\n'):
                    if len(raw)>=MAX_LINE:
                        while raw and not raw.endswith(b'\n') and stream.tell()<st.st_size:
                            raw=stream.readline(min(MAX_LINE,st.st_size-stream.tell()))
                        if raw.endswith(b'\n'):
                            part['offset']=stream.tell()
                            part['skips']+=1
                            continue
                    break
                try:
                    record(raw,part,start)
                except (ValueError,TypeError,AttributeError,RecursionError):
                    part['skips']+=1
                part['offset']=stream.tell()
            if stream.tell()<st.st_size:
                raise OSError('truncated')
        current=path.lstat()
        if current.st_ino!=st.st_ino or current.st_size<st.st_size:
            raise OSError('rotated')
        part.update(size=st.st_size,mtime=st.st_mtime_ns)
        files[path]=part

    def _collect_file(self,path,kind,start,files,stats):
        for attempt in range(2):
            try:
                self._read(path,kind,start,files)
                return
            except OSError as exc:
                if attempt==0:
                    stats['retriedFiles']+=1
                elif isinstance(exc,PermissionError):
                    reason='日志文件读取权限不足'
                elif isinstance(exc,FileNotFoundError) or exc.args in (('rotated',),('truncated',)):
                    reason='读取时日志文件发生变动'
                else:
                    reason='重试后仍有日志文件无法读取'
        # Do not restore deleted, replaced or truncated records from the cache.
        try:
            current=path.lstat()
        except FileNotFoundError:
            return
        except OSError:
            current=None
        stats['errors']+=1
        stats['failedFiles']+=1
        _reason(stats,reason)
        old=self.parts.get(path)
        if (old and current and stat.S_ISREG(current.st_mode) and current.st_ino==old['inode']
                and current.st_size>=old['size'] and current.st_mtime_ns>=old['mtime']):
            files[path]=old
            stats['retainedFiles']+=1

    def collect(self,day=None,now=None):
        # Keep full identifiers out of the serializable activity report.
        self.copy_ids={}
        now=now_ms() if now is None else now
        day=day or local_day(now)
        start=stamp(day+'T00:00:00+08:00')
        if start<0 or start>now:
            raise ValueError('date')
        if day!=self.day:
            self.parts={}
            self.day=day
        files={}
        summary={k:dict(files=0,errors=0,live=True,failedFiles=0,skippedRows=0,
                        retainedFiles=0,retriedFiles=0,reasons=[]) for k in self.roots}
        zeros=set()
        for kind,root in self.roots.items():
            try:
                if not stat.S_ISDIR(root.stat().st_mode):
                    raise NotADirectoryError
                if kind=='ai':
                    paths=root.glob('[0-9][0-9][0-9][0-9]/[0-9][0-9]/[0-9][0-9]/rollout-*.jsonl')
                else:
                    paths=[]
                    for folder in root.iterdir():
                        if not folder.name.endswith('Z') or folder.is_symlink():continue
                        at=stamp(folder.name[:11]+folder.name[11:19].replace('-',':')+'Z')
                        if not start<=at<start+DAY:continue
                        paths.append(folder/'events.jsonl')
                        try:
                            meta=folder/'metadata.json'
                            if meta.is_file() and meta.stat().st_size<65536:
                                m=json.loads(meta.read_bytes())
                                if m.get('endedAt') and m.get('eventCount')==0:zeros.add(at)
                        except (OSError,ValueError,AttributeError):pass
                for path in paths:
                    self._collect_file(path,kind,start,files,summary[kind])
            except OSError as exc:
                summary[kind]['errors']+=1
                if isinstance(exc,PermissionError):
                    _reason(summary[kind],'日志目录读取权限不足')
                elif isinstance(exc,(FileNotFoundError,NotADirectoryError)):
                    _reason(summary[kind],'未找到日志目录')
                else:
                    _reason(summary[kind],'无法遍历日志目录')
        self.parts=files
        n=min(144,1+(now-start)//STEP)
        bins=[[[0]*7,int(start+i*STEP in zeros),[0]*5,[0]*5] for i in range(n)]
        sessions=[[set(),set()] for _ in bins]
        seen=set()
        latest={'ai':0,'mac':0}
        app_activity={name:{} for name in ACTIVITY_APPS.values()}
        ids={}
        events=[]
        for entry in files.values():
            kind=entry['kind']
            summary[kind]['files']+=1
            summary[kind]['errors']+=entry['skips']
            summary[kind]['skippedRows']+=entry['skips']
            for at,role,sid,action,key,call in entry['rows']:
                if at>now:continue
                if key:
                    marker=('call',key) if call else (kind,sid,action,key)
                    if marker in seen:continue
                    seen.add(marker)
                i=(at-start)//STEP
                b=bins[i]
                latest[kind]=max(latest[kind],at)
                if kind=='mac':
                    b[1]=1
                    b[0][action]+=1
                    if action in ACTIVITY_APPS:
                        slots=app_activity[ACTIVITY_APPS[action]]
                        slot=slots.setdefault(i,[start+i*STEP,0,0])
                        slot[1]+=1
                        slot[2]=max(at,slot[2])
                    continue
                k=int(role=='sub')
                short=ids.setdefault(sid,len(ids)+1)
                if call:
                    b[k+2][0]+=1
                    sessions[i][k].add(short)
                if action in ('started','finished','aborted'):
                    b[k+2][{'started':1,'finished':2,'aborted':3}[action]]+=1
                events.append([at,short,k,action,int(call)])
        for b,s in zip(bins,sessions):
            for k in (0,1):
                b[k+2][4]=len(s[k])
        for stats in summary.values():
            if stats['skippedRows']:
                _reason(stats,f"格式异常或行过长，跳过 {stats['skippedRows']} 行")
            if stats['retainedFiles']:
                _reason(stats,f"有 {stats['retainedFiles']} 个文件沿用上次读取结果")
        events.sort(key=lambda row:row[0])
        titles=self._titles(ids)
        self.copy_ids={short:sid for sid,short in ids.items() if session_uuid(sid)}
        kinds={}
        parents={}
        for entry in files.values():
            if entry['kind']!='ai':continue
            ident=ids.get(entry['session'])
            if ident is None:continue
            if entry['role']=='sub':kinds[ident]='sub'
            elif entry.get('exec'):kinds[ident]='exec'
            else:kinds[ident]='main'
            if ident in titles or entry['role']=='sub':continue
            at=entry.get('created',-1)
            when=dt.datetime.fromtimestamp(at/1000,ZONE).strftime('%H:%M') if at>0 else ''
            base='命令行任务' if entry.get('exec') else '桌面会话'
            titles[ident]=base+(' · '+when+' 启动' if when else '')
        for entry in files.values():
            if entry.get('role')!='sub':continue
            ident=ids.get(entry['session'])
            if ident is None:continue
            parent_id=ids.get(entry.get('parent',''))
            if parent_id is not None and parent_id!=ident:
                parents[ident]=parent_id
            if ident in titles:continue
            parent=titles.get(parents.get(ident))
            role=entry.get('agent') or '子代理'
            titles[ident]=role+(' · '+parent if parent else '')
        return dict(start=start,bins=bins,unique=[len(set.union(*(s[k] for s in sessions))) for k in (0,1)],
                    events=events,titles=titles,kinds=kinds,parents=parents,latest=latest,summary=summary,at=now,day=day,
                    appActivity={name:sorted(slots.values()) for name,slots in app_activity.items()})
