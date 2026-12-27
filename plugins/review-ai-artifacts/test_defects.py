"""2026-12-27 점검에서 재현한 결함이 되살아나지 않는지 본다. 결함 하나에 검사 하나이고, 하나가 실패해도 나머지를 끝까지 돌린다.

임시 폴더와 빈 포트만 쓴다. 화면 검사는 Playwright 가 없으면 건너뛴다.

    python3 test_defects.py            # 전부
    python3 test_defects.py 링크 잠금   # 이름에 그 말이 든 검사만
"""
import contextlib, datetime, importlib.util, json, os, pathlib, re, shutil, socket, subprocess, sys, tempfile, time, unicodedata, urllib.error, urllib.request, uuid

SKILL = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(SKILL))
import events
try: from playwright.sync_api import sync_playwright
except ImportError: sync_playwright = None

TMP = pathlib.Path(tempfile.mkdtemp(prefix="rv-defects-")).resolve()
nfc = lambda s: unicodedata.normalize("NFC", str(s)); nfd = lambda s: unicodedata.normalize("NFD", str(s))
CASES, PROCS, USED = [], [], set()
PAGE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>검사</title>%s</head><body>
<h1 id="h">제목</h1><p id="p">본문</p><p><a id="k" href="https://example.com/x">링크 글자 둘</a></p>
<details id="d"><summary>부록</summary><table><tr><td id="c">12,345건</td></tr></table></details>
</body></html>"""


def case(name, browser=False):
    return lambda f: CASES.append((name, browser, f)) or f


def mk(name, html=PAGE % "", file="doc.html"):
    folder = TMP / name; folder.mkdir(parents=True); doc = folder / file; doc.write_text(html, encoding="utf-8"); return doc


def call(port, path, body=None, timeout=15):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
                                 headers={} if body is None else {"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
    with urllib.request.urlopen(req, timeout=timeout) as r: t = r.read().decode()
    return json.loads(t) if t.startswith(("{", "[")) else t


def boot(doc, session="me", *extra, cwd=None, arg=None, watch=True):
    for port in range(8990, 8900, -1):
        with socket.socket() as s:
            if port not in USED and s.connect_ex(("127.0.0.1", port)): break
    else: raise SystemExit("빈 포트가 없습니다")
    USED.add(port)
    PROCS.append(subprocess.Popen([sys.executable, "-B", str(SKILL / "review.py"), arg or str(doc), "--no-open", "--port", str(port), "--agent", "Claude", "--session", session, *extra],
                                  cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for _ in range(80):
        with contextlib.suppress(Exception):
            if call(port, "/health", timeout=1).get("owner") == session: break
        time.sleep(.1)
    else: raise AssertionError("서버가 뜨지 않았다")
    if watch: call(port, f"/watch?session={session}&label={session}", {})
    return port


def cli(*args, cwd=None): return subprocess.run([sys.executable, "-B", str(SKILL / "review.py"), *map(str, args)], cwd=cwd, capture_output=True, text=True)
def log_of(doc): return doc.parent / "_review_events.jsonl"
def note(text="봐 주세요"): return {"id": str(uuid.uuid4()), "edits": [], "comments": [{"n": 1, "path": "#p", "anchor": "", "quote": None, "text": text}], "final": False}
def seed(doc, status="done", owner="me", **kw):
    row = dict(note(), ts=datetime.datetime.now().isoformat(timespec="seconds"), doc=str(doc), status=status, owner=owner, approved=False, delivery="manual", **kw)
    with log_of(doc).open("a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return row
def hook():
    spec = importlib.util.spec_from_file_location("rv_hook", SKILL / "hook.py"); h = importlib.util.module_from_spec(spec); spec.loader.exec_module(h)
    h.CFG_DIR = TMP / "cfg"; h.CONFIG, h.STATE = h.CFG_DIR / "config.json", h.CFG_DIR / "state.json"; return h


# ── 서버 · 명령 · 훅 ────────────────────────────────────────────────────────

@case("이어받기: 한글 폴더에서 상대 경로로 불러도 묻힌 제출과 다른 판을 찾는다")
def _():
    doc = mk(nfd("한글-폴더")); row = events.submit(log_of(doc), nfc(doc), "Claude", "html", note(), owner="old")
    other = doc.with_name("do_c.md"); other.write_text("# x\n", encoding="utf-8"); p2 = boot(other, "old", cwd=doc.parent, arg=nfd(other))
    port = boot(doc, "boss", "--takeover", cwd=doc.parent, arg="doc.html")
    assert events.read(log_of(doc))[0]["owner"] == "boss", "묻힌 제출이 옛 주인 앞으로 남았다"
    assert call(port, "/status")["pending_count"] == 1
    r = subprocess.Popen([sys.executable, "-B", str(SKILL / "review.py"), "doc.html", "--session", "boss3", "--takeover", "--no-open", "--port", str(port)], cwd=doc.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True); PROCS.append(r)
    head = "".join(r.stdout.readline() for _ in range(3)); assert str(p2) in head, f"같은 문서의 다른 판을 알리지 않았다: {head}"


@case("완료 처리: 문서가 지워지거나 이름이 바뀌어도 된다. 남의 문서 제출은 여전히 거부한다")
def _():
    doc = mk("renamed"); a, b = seed(doc, "new"), seed(doc, "new"); new = doc.with_name("doc-v2.html"); doc.rename(new)
    st = lambda i: next(r["status"] for r in events.read(log_of(doc)) if r["id"] == i)
    r = cli(doc, "--ack", a["id"]); assert r.returncode == 0 and st(a["id"]) == "done", "옛 경로: " + r.stderr[-200:]
    r = cli(new, "--ack", b["id"]); assert r.returncode == 0 and st(b["id"]) == "done", "새 경로: " + r.stderr[-200:]
    other = mk("two"); c = seed(other, "new"); wrong = other.with_name("else.html"); wrong.write_text("x", encoding="utf-8")
    assert cli(wrong, "--ack", c["id"]).returncode != 0 and events.read(log_of(other))[0]["status"] == "new", "다른 문서 이름으로 완료 처리가 됐다"


@case("제출 기록: 깨진 줄이 있어도 읽고 쓰며, 그 줄을 지우지 않는다")
def _():
    doc = mk("broken"); port = boot(doc); first = call(port, "/confirm", note())
    with log_of(doc).open("a", encoding="utf-8") as f: f.write('{"id": "쓰다 만 줄')   # 줄바꿈도 없이 끊겼다
    assert call(port, "/status")["pending_count"] == 1
    second = call(port, "/confirm", note()); assert call(port, "/status")["pending_count"] == 2, "깨진 줄 뒤에 붙어 새 제출이 사라졌다"
    r = cli("--doctor"); assert re.search(rf"✗ {port} .*\n(.*\n)*?.*읽을 수 없는 줄 1개", r.stdout), r.stdout
    for e in (first, second): assert cli(doc, "--ack", e["id"]).returncode == 0
    assert call(port, "/status")["pending_count"] == 0 and "쓰다 만 줄" in log_of(doc).read_text(encoding="utf-8")


@case("제출 기록: 줄 구분 문자(U+2028)가 든 댓글이 기록을 깨지 않는다")
def _():
    doc = mk("sep"); port = boot(doc); e = call(port, "/confirm", note("앞 줄\u2028뒷 줄\x85끝"))
    assert call(port, "/status")["pending_count"] == 1 and events.read(log_of(doc))[0]["comments"][0]["text"] == "앞 줄\u2028뒷 줄\x85끝"
    assert cli(doc, "--ack", e["id"]).returncode == 0 and events.read(log_of(doc))[0]["status"] == "done"
    (doc.parent / "_review_feed.jsonl").write_text(json.dumps({"ts": "", "doc": str(doc), "agent": "a", "text": "앞\u2028뒤"}, ensure_ascii=False) + "\n", encoding="utf-8")
    assert len(call(port, "/feed")) == 1, "대화 기록의 줄이 둘로 갈라졌다"


@case("점검(--doctor): 상태를 읽지 못하는 서버를 목록에서 빼지 않는다")
def _():
    doc = mk("sick"); port = boot(doc); log_of(doc).mkdir()   # 기록 자리에 폴더가 있어 /status 가 죽는다
    r = cli("--doctor"); assert re.search(rf"✗ {port} ", r.stdout) and r.returncode == 1, r.stdout + r.stderr[-300:]


@case("잠금: 주인이 죽고 남은 잠금은 풀고, 살아 있는 잠금은 건드리지 않는다")
def _():
    doc = mk("lock"); log = log_of(doc); lock = log.with_name(log.name + ".lock"); lock.mkdir(); os.utime(lock, (time.time() - 60,) * 2)
    t0 = time.time(); events.submit(log, doc, "Claude", "html", note()); assert time.time() - t0 < 2 and not lock.exists(), "남은 잠금이 풀리지 않았다"
    lock.mkdir(); assert events.reap(lock) is None and lock.exists(), "방금 잡힌 잠금을 치웠다"; lock.rmdir()
    code = "import sys,pathlib,uuid; sys.path.insert(0,sys.argv[1]); import events\nfor _ in range(15): events.submit(pathlib.Path(sys.argv[2]),sys.argv[3],'Claude','html',{'id':str(uuid.uuid4()),'edits':[],'comments':[]})"
    lock.mkdir(); os.utime(lock, (time.time() - 60,) * 2)   # 여럿이 한꺼번에 남은 잠금을 만나도 기록이 사라지지 않는다
    ps = [subprocess.Popen([sys.executable, "-B", "-c", code, str(SKILL), str(log), str(doc)]) for _ in range(6)]
    assert all(p.wait(timeout=60) == 0 for p in ps) and len(events.read(log)) == 91 and events.broken(log) == 0, len(events.read(log))


@case("유휴 종료: 다른 프로세스의 탐색 요청은 세지 않고, 열린 탭의 요청만 센다")
def _():
    port = boot(mk("idle")); idle = lambda: call(port, "/health")["idle_for"]
    time.sleep(1.2); [call(port, p) for p in ("/doc", "/status", "/health", "/changes", "/feed")]; assert idle() >= 1, "탐색 요청이 유휴 시계를 되돌렸다"
    call(port, "/mtime"); assert idle() < 1, "열린 탭의 요청을 세지 않는다"


@case("훅: 공백이 든 경로의 산출물을 잡는다")
def _():
    h = hook(); doc = mk("공백 든 폴더", file="out put.html"); plain = mk("plain", file="a.html"); (plain.parent / "README.md").write_text("x", encoding="utf-8")
    esc = str(doc).replace(" ", "\\ ")
    for cmd in (f'python3 b.py > "{doc}"', f"cp a '{doc}'", f"cp a {esc}", f"""echo "it's" && python3 -c "open('{doc}')" """):
        assert h.candidates_from_command(cmd, str(TMP)) == [doc], cmd
        assert str(doc.parent) in h.dirs_from_tool("Bash", {"command": cmd}, str(TMP)), cmd
    assert h.candidates_from_command(f'cat "{plain}" "{plain.parent}/README.md"', str(TMP)) == [plain], "산출물이 아닌 파일이 끼었다"


@case("훅: 편집기를 띄우지 못하면 띄웠다고 말하지 않는다")
def _():
    h = hook(); (TMP / "cfg").mkdir(exist_ok=True); gone = TMP / "없는-문서.html"; got = []
    assert h.launch(gone, "Claude", "s", str(TMP)) is None
    def emit(ev, ctx): got.append(ctx); raise SystemExit
    h.emit = emit
    with contextlib.suppress(SystemExit): h.instruct("PostToolUse", gone, {"mode": "always"}, "Claude", "s")
    assert len(got) == 1 and "띄우지 못했다" in got[0] and "localhost" not in got[0], got


@case("저장 거부: 문서가 #__rv_bar 를 글자로 품은 것은 통과하고, 편집기 요소가 섞이면 막는다")
def _():
    doc = mk("leak"); port = boot(doc)
    def save(html):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/save", data=html.encode(), headers={"Origin": f"http://127.0.0.1:{port}"})
        try: return urllib.request.urlopen(req, timeout=10).status
        except urllib.error.HTTPError as e: return e.code
    for ok in ("<style>html:has(#__rv_bar){top:1px}</style>", "<p>편집기의 <code>id=\"__rv_bar\"</code> 와 data-rv-note 설명</p>", "<script>var t='<div id=\"__rv_bar\">'</script>"):
        assert save(f"<!doctype html><html><head></head><body>{ok}</body></html>") == 200, ok
    for bad in ('<div id="__rv_bar"></div>', '<p class="a" data-rv-note="">x</p>', '<span title="a > b" class="__rv_pin">x</span>', '<script id="__rv_js">1</script>'):
        assert save(f"<!doctype html><html><head></head><body>{bad}</body></html>") == 400, bad


@case("md 보기: 코드 속 별표 · 곱셈 별표 · 번호 목록 · 첫 항목이 두 줄인 목록 · ~~~ 코드 · 표 안 줄바꿈")
def _():
    doc = mk("md", "# 제목\n\n`*.html` 과 `*.md` 를 **굵게** 보고 *기울임* 도 본다\n\n가중치 * 표본 * 보정\n\n| 기간 | 1월<br>2월 |\n|---|---|\n\n1) 첫째\n2) 둘째\n\n문단\n\n3. 셋째\n   이어진 줄\n   - 하위\n\n~~~\n<b>코드</b>\n~~~\n\n`<br>` 끝\n", "v.md")
    b = re.search(r"<body>(.*?)<p class=\"mdnote\"", call(boot(doc), "/"), re.S).group(1)
    for want in ("<code>*.html</code> 과 <code>*.md</code> 를 <b>굵게</b> 보고 <i>기울임</i> 도", "<p>가중치 * 표본 * 보정</p>", "1월<br>2월", "<ol><li>첫째</li><li>둘째</li></ol>",
                 '<ol start="3"><li>셋째 이어진 줄<ul><li>하위</li></ul></li></ol>', "<pre><code>&lt;b&gt;코드&lt;/b&gt;</code></pre>", "<code>&lt;br&gt;</code> 끝"): assert want in b, f"{want}\n{b}"


# ── 화면 ────────────────────────────────────────────────────────────────────

def last(doc): return events.read(log_of(doc))[-1]
def say(pg, sel, text):
    pg.click(sel, button="right"); pg.locator("#__rv_pop textarea").type(text); pg.keyboard.press("Enter"); pg.wait_for_selector("#__rv_pop", state="detached")
def add(pg, sel, text): pg.dblclick(sel); pg.keyboard.press("End"); pg.keyboard.type(text); pg.click("#h")
def send(pg, doc, n=1):
    pg.click("#__rv_ok")
    for _ in range(50):
        if log_of(doc).exists() and len(events.read(log_of(doc))) >= n: return last(doc)
        pg.wait_for_timeout(100)
    raise AssertionError("제출이 기록되지 않았다: " + pg.inner_text("#__rv_st"))


@case("화면 · 저장: 문서 CSS 가 #__rv_bar 를 가리켜도 글자 수정이 제출되고 파일에 남는다", True)
def _(new):
    doc = mk("s1", PAGE % "<style>html:has(#__rv_bar){scroll-padding-top:82px}</style>"); pg = new(boot(doc)); add(pg, "#p", " 추가")
    assert send(pg, doc)["edits"][0]["after"] == "본문 추가"; t = doc.read_text(encoding="utf-8"); assert ">본문 추가<" in t and "html:has(#__rv_bar)" in t


@case("화면 · 수정 기록: 고친 자리가 숨은 뒤 제출해도 고친 글이 남는다", True)
def _(new):
    doc = mk("s2"); port = boot(doc); pg = new(port); pg.click("#d > summary"); add(pg, "#c", " (확정)"); pg.click("#d > summary")
    e = send(pg, doc); assert [(x["before"], x["after"]) for x in e["edits"]] == [("12,345건", "12,345건 (확정)")], e["edits"]
    pg.wait_for_timeout(300); say(pg, "#p", "다음 회차"); pg.wait_for_function("!document.getElementById('__rv_ok').disabled", timeout=9000)
    assert send(pg, doc, 2)["edits"] == [], "앞 회차의 수정이 다시 실렸다"
    doc = mk("s2b"); pg = new(boot(doc)); pg.click("#d > summary"); pg.dblclick("#c"); pg.click("#h"); pg.click("#d > summary"); say(pg, "#p", "의견")
    assert send(pg, doc)["edits"] == [], "고치지 않은 칸이 수정으로 실렸다"
    deck = PAGE.replace('<p id="p">본문</p>', '<p id="p">매출 1건<br>둘째 줄</p>') % ""
    for i, hide in enumerate(("display='none'", "visibility='hidden'")):
        doc = mk(f"s2c{i}", deck); pg = new(boot(doc)); add(pg, "#p", "!"); pg.evaluate(f"document.getElementById('p').style.{hide}")
        assert send(pg, doc)["edits"][0]["after"] == "매출 1건\n둘째 줄!", last(doc)["edits"]
    doc = mk("s2d"); pg = new(boot(doc)); pg.click("#d > summary"); add(pg, "#c", "!"); pg.click("#d > summary"); pg.keyboard.press("Control+z"); say(pg, "#p", "의견")
    assert send(pg, doc)["edits"] == [], "숨은 자리의 실행취소가 수정으로 실렸다"


@case("화면 · 링크: 고치는 중에 다시 이중클릭해도 주소가 남고, 주소 없는 링크에 주소가 생기지 않는다", True)
def _(new):
    doc = mk("s3", (PAGE % "").replace('<p id="p">본문</p>', '<p id="p">본문 <a id="n">이름표</a></p>')); pg = new(boot(doc))
    pg.dblclick("#k"); pg.dblclick("#k"); pg.keyboard.press("End"); pg.keyboard.type("X"); pg.click("#h"); add(pg, "#n", "Y")
    e = send(pg, doc); t = doc.read_text(encoding="utf-8")
    assert 'href="https://example.com/x"' in t and "null" not in t and '<a id="n">이름표Y</a>' in t, re.findall(r"<a [^>]*>", t); assert len(e["edits"]) == 2, e["edits"]


@case("화면 · 부록: 펼쳐 본 것이 파일에 남지 않고, 새 판을 불러와도 펼친 채다", True)
def _(new):
    doc = mk("s4", (PAGE % "").replace("</body>", '<details id="o" open=""><summary>원래 펼침</summary>x</details></body>')); pg = new(boot(doc))
    pg.click("#d > summary"); pg.click("#o > summary"); add(pg, "#p", "!"); send(pg, doc); t = doc.read_text(encoding="utf-8")
    assert '<details id="d">' in t and '<details id="o" open="">' in t, re.findall(r"<details[^>]*>", t)
    pg.wait_for_timeout(2500); pg.evaluate("window.__old=1"); doc.write_text(t.replace("본문!", "새 판"), encoding="utf-8"); pg.wait_for_function("!window.__old", timeout=9000)
    pg.wait_for_selector("#__rv_bar"); assert pg.evaluate("document.getElementById('d').open") and pg.inner_text("#p") == "새 판", "새로 고친 뒤 부록이 접혔다"


@case("화면 · 상태줄: 지난 회차 완료 문구가 지금 하는 일의 안내와 말풍선을 덮지 않는다", True)
def _(new):
    doc = mk("s5"); seed(doc, result="지난 회차 반영 완료"); pg = new(boot(doc)); st = lambda: pg.inner_text("#__rv_st")
    pg.wait_for_function("document.getElementById('__rv_st').textContent==='지난 회차 반영 완료'", timeout=6000)   # 새로 연 화면은 결과를 한 번 보여 준다
    say(pg, "#p", "의견"); pg.wait_for_timeout(2600); assert st() == "댓글 1개 (제출 전)", st()
    pg.mouse.move(600, 500); pg.hover("#__rv_ok"); pg.wait_for_timeout(2600); assert pg.locator("#__rv_tip").count() == 1, "말풍선이 사라졌다"
    e = send(pg, doc, 2); pg.wait_for_timeout(2600); assert "제출이 완료되었습니다" in st(), st()
    say(pg, "#h", "하나 더"); pg.wait_for_timeout(2600); assert st() == "댓글 1개 (제출 전)", st()
    pg.click(".__rv_pin"); pg.click("#__rv_pop [data-del]"); pg.wait_for_timeout(2600); assert "제출이 완료되었습니다" in st(), "댓글을 지운 뒤 대기 안내가 돌아오지 않는다: " + st()
    cli(doc, "--ack", e["id"], "--result", "이번 회차 반영"); pg.wait_for_timeout(2600); assert st() == "이번 회차 반영", st()


@case("화면 · 상태줄: 지켜보는 세션이 없다는 경고는 작업 중에도 보인다", True)
def _(new):
    doc = mk("s6"); seed(doc, "new"); pg = new(boot(doc, watch=False)); say(pg, "#p", "의견"); pg.wait_for_timeout(2600)
    assert "지켜보는 Claude 세션이 없습니다" in pg.inner_text("#__rv_st") and pg.is_visible("#__rv_copy")


@case("화면 · 말풍선: 제출이 실제로 가는 세션을 보여 준다", True)
def _(new):
    doc = mk("s7"); port = boot(doc, "owner-A", "--session-label", "주인A", watch=False); pg = new(port)
    tip = lambda: (pg.mouse.move(600, 500), pg.hover("#__rv_ok"), pg.inner_text("#__rv_tip"))[2]
    pg.wait_for_timeout(2300); assert "주인A" in tip()
    call(port, "/watch?session=taker-B&label=taker-label", {}); pg.wait_for_timeout(2300); t = tip(); assert "taker-label" in t and "주인A" not in t, t
    say(pg, "#p", "의견"); assert send(pg, doc)["owner"] == "taker-B"
    call(port, "/watch?session=owner-A&label=owner-label", {}); pg.wait_for_timeout(2300); pg.select_option("#__rv_to", "taker-B"); assert "taker-label" in tip()
    pg.select_option("#__rv_to", "owner-A"); assert "taker-label" not in tip()


@case("화면 · 삽입: 스크립트 속 </body> 에 끼어들지 않고, </body> 뒤의 내용도 저장에 남는다", True)
def _(new):
    doc = mk("s8", '<!doctype html><html><head><meta charset="utf-8"><title>t</title></head><body><h1 id="h">제목</h1>\n<script>var tpl="<html><head></head><body><p>x</p></body></html>";document.getElementById("h").dataset.ok="1"</script>\n'
                   '<p id="p">본문</p></body>\n<script id="tail">window.tail=1</script></html>'); pg = new(boot(doc))
    assert pg.evaluate("[document.getElementById('h').dataset.ok, window.tail, tpl]") == ["1", 1, "<html><head></head><body><p>x</p></body></html>"] and not pg.errors, pg.errors
    add(pg, "#p", "!"); send(pg, doc); t = doc.read_text(encoding="utf-8"); assert ">본문!<" in t and 'id="tail"' in t and "__rv_" not in t, t


def main():
    want = sys.argv[1:]; todo = [c for c in CASES if not want or any(w in c[0] for w in want)]; failed = skipped = 0
    with (sync_playwright() if sync_playwright else contextlib.nullcontext()) as pw:
        br = pw.chromium.launch() if pw and any(b for _, b, _ in todo) else None
        def new(port):
            pg = br.new_page(viewport={"width": 1280, "height": 800}); pg.errors = []; pg.on("pageerror", lambda e: pg.errors.append(str(e))); pg.on("dialog", lambda d: d.accept())
            pg.goto(f"http://localhost:{port}/"); pg.wait_for_selector("#__rv_bar", timeout=6000); return pg
        for name, browser, f in todo:
            if browser and not br: skipped += 1; continue
            try: f(new) if browser else f(); print("·", name, flush=True)
            except Exception as e: failed += 1; print("✗", name, "\n    ", type(e).__name__, str(e)[:700].replace("\n", "\n      "), flush=True)
            for p in PROCS: p.terminate()
            for p in PROCS: p.wait(timeout=5)
            PROCS.clear()
        if br: br.close()
    print(f"{'실패 ' + str(failed) + '건' if failed else '통과'} — 검사 {len(todo)}건" + (f" · playwright 가 없어 {skipped}건 건너뜀" if skipped else "")); return failed


if __name__ == "__main__":
    try: code = main()
    finally:
        for p in PROCS: p.kill()
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if code else 0)
