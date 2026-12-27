"""Durable review submission and Codex queue delivery (stdlib only)."""
import contextlib
import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import unicodedata
import uuid

def nfc(s): return unicodedata.normalize('NFC', str(s))   # macOS 한글 경로(NFD)와 제출 기록(NFC)을 같은 문서로 본다

STALE_LOCK = 10   # 초. 잠금은 기록 한 줄을 쓰는 동안(밀리초)만 잡는다. 이보다 오래된 잠금은 쥔 프로세스가 죽고 남긴 것이다

def reap(lock):
    # 남은 잠금을 치운다. 여럿이 동시에 치우면 한쪽이 방금 새로 잡힌 잠금까지 지울 수 있어, 치우는 일도 한 번에 하나만 한다.
    guard = lock.with_name(lock.name + '.reap')
    try: guard.mkdir()
    except FileExistsError: return
    try:
        if time.time() - lock.stat().st_mtime > STALE_LOCK: lock.rmdir()
    except FileNotFoundError: pass
    finally: guard.rmdir()

@contextlib.contextmanager
def locked(events):
    # A directory lock also works on Windows and across server/ack processes.
    lock = events.with_name(events.name + '.lock')
    deadline = time.monotonic() + 10
    while True:
        try:
            lock.mkdir(); break
        except FileExistsError:
            reap(lock)
            if time.monotonic() >= deadline:
                raise TimeoutError('제출 기록이 사용 중입니다. 잠시 후 다시 시도하세요.')
            time.sleep(.05)
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError): lock.rmdir()

def _lines(events):
    # '\n' 으로만 나눈다. splitlines() 는 댓글에 붙여 넣은 U+2028 같은 글자에서도 줄을 갈라 멀쩡한 기록을 깨뜨린다.
    return [l for l in events.read_text(encoding='utf-8', errors='surrogateescape').split('\n') if l.strip()] if events.exists() else []

def _parse(line):
    try: row = json.loads(line)
    except ValueError: return None
    return row if isinstance(row, dict) else None

def read(events):   # 읽을 수 없는 줄 하나가 그 폴더의 제출을 전부 막지 않게 건너뛴다. 몇 줄인지는 broken() 이 센다 (--doctor 가 알린다)
    return [r for r in map(_parse, _lines(events)) if r is not None]

def broken(events):
    return sum(_parse(l) is None for l in _lines(events))

def update(events, event_id, **fields):
    with locked(events):
        lines = _lines(events)
        i, row = next(((i, r) for i, r in enumerate(map(_parse, lines)) if r and r.get('id') == event_id), (None, None))
        if row is None:
            raise ValueError('제출 ID를 찾지 못했습니다.')
        row.update(fields)
        lines[i] = json.dumps(row, ensure_ascii=False)   # 나머지 줄은 읽을 수 없는 줄까지 그대로 둔다
        tmp = events.with_name(events.name + '.tmp')
        with tmp.open('w', encoding='utf-8', errors='surrogateescape') as f:
            f.writelines(l + '\n' for l in lines)
            f.flush(); os.fsync(f.fileno())
        os.replace(tmp, events)
        return row

def submit(events, doc, agent, source, payload, thread=None, executable=None, owner=None):
    event_id = str(uuid.UUID(payload.get('id') or str(uuid.uuid4())))
    if not isinstance(payload.get('edits'), list) or not isinstance(payload.get('comments'), list):
        raise ValueError('edits와 comments는 목록이어야 합니다.')
    with locked(events):
        existing = next((r for r in read(events) if r.get('id') == event_id), None)
        if existing:
            if nfc(existing.get('doc', '')) != nfc(doc):
                raise ValueError('다른 문서의 제출 ID입니다.')
            return existing  # Same request retried: never queue it twice.
        final = bool(payload.get('final'))   # '마무리' — 수정이 있어도 이걸로 끝, 더 고칠 것 없음
        conflict = bool(payload.get('conflict'))   # 화면이 옛 판이라 파일에 저장하지 못했다 — edits 는 에이전트가 현재 파일에 before→after 로 적용한다
        row = dict(id=event_id, edits=payload['edits'], comments=payload['comments'], final=final, conflict=conflict,
                   approved=final or (not payload['edits'] and not payload['comments']),
                   ts=datetime.datetime.now().isoformat(timespec='seconds'), doc=str(doc),
                   agent=agent, source=source, status='new', thread_id=thread, owner=owner,
                   delivery='pending' if thread and executable else 'manual')
        data = events.read_bytes() if events.exists() else b''
        with events.open('a', encoding='utf-8') as f:   # 쓰다 끊긴 줄에 이어 붙으면 이 제출까지 못 읽는다
            f.write(('\n' if data and not data.endswith(b'\n') else '') + json.dumps(row, ensure_ascii=False) + '\n'); f.flush(); os.fsync(f.fileno())
    if not thread or not executable:
        return row
    message = (f'[review-ai-artifacts] 사용자 제출이 저장되었습니다. 이벤트 ID: {event_id}\n'
               f'문서: {doc}\n제출 파일: {events}\n'
               '이 ID의 수정·댓글을 읽고 반영하세요. 사용자 HTML 편집을 보존하고 원본에도 동기화하세요. '
               '해당 문서의 검토 승인은 외부 배포·공유 승인이 아닙니다. '
               '이미 처리한 ID면 중복 작업하지 마세요. 완료 후 스킬의 --ack 절차로 처리 결과를 기록하세요.')
    try:
        result = subprocess.run([executable, 'queue', '--thread', thread, '--message', message],
                                capture_output=True, text=True, timeout=20)
        delivery = 'queued' if result.returncode == 0 else 'failed'
    except subprocess.TimeoutExpired:
        delivery = 'unknown'  # Queue may have accepted it; do not retry automatically.
    except OSError:
        delivery = 'failed'
    return update(events, event_id, delivery=delivery)

def status(events, doc, thread=None, owner=None):
    # 남의 세션 제출은 이 화면의 대기 건수가 아니다 (owner 없는 구형 줄은 포함).
    # owner 로 집합을 주면 그 세션들 전부를 이 화면 것으로 본다 — 주인이 끊겨 이어받은 세션 앞으로 간 제출을 놓치지 않는다.
    allowed = owner if isinstance(owner, (set, frozenset)) else ({owner} if owner else None)
    rows = [r for r in read(events) if nfc(r.get('doc', '')) == nfc(doc) and (allowed is None or r.get('owner') is None or r.get('owner') in allowed)]
    row = rows[-1] if rows else {}
    result = {k:row.get(k) for k in ('id','status','delivery','result','approved','final','conflict')}
    result.update(automatic=bool(thread), pending_count=sum(r.get('status') == 'new' for r in rows))
    return result
