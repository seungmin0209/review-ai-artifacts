"""Agent 대화 창 — 여러 Agent 가 남긴 말(_review_feed.jsonl)이 오른쪽 창에 받기 전용으로 쌓이는지 본다.

말이 없으면 창도 단추도 없다 · 이 문서의 말만 보인다 · 창 안의 이중클릭·우클릭은 편집기 조작이 아니다 ·
저장한 파일에 창이 섞이지 않는다 · 접어 두면 새 말은 건수로만 보인다. Playwright 가 없으면 건너뛴다.

    python3 test_feed.py
"""
import json, pathlib, re, subprocess, sys, tempfile, time

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("건너뜀 — playwright 가 없다"); sys.exit(0)

SKILL = pathlib.Path(__file__).resolve().parent
d = pathlib.Path(tempfile.mkdtemp()).resolve(); doc = d / "doc.html"; feed = d / "_review_feed.jsonl"
doc.write_text('<!doctype html><html><head><meta charset="utf-8"></head><body><h1>제목</h1><p id="a">본문 하나</p></body></html>', encoding="utf-8")
say = lambda agent, text, kind="", to=doc: open(feed, "a", encoding="utf-8").write(json.dumps({"ts": "2026-12-07T23:50:00", "doc": str(to), "agent": agent, "kind": kind, "text": text}, ensure_ascii=False) + "\n")
log = d / "log"
srv = subprocess.Popen([sys.executable, str(SKILL / "review.py"), str(doc), "--agent", "Claude", "--no-open", "--session", "test-feed"], stdout=open(log, "w"), stderr=subprocess.STDOUT)
try:
    m = None
    for _ in range(50):
        m = re.search(r"http://localhost:(\d+)/", log.read_text(encoding="utf-8"))
        if m: break
        time.sleep(.1)
    assert m, "서버가 뜨지 않았다"
    # 변경 표시는 마지막 한 건이 아니라 최근 묶음(10분)이다 — Agent 마다 따로 완료 처리해도 먼저 끝난 쪽이 남는다
    import urllib.request
    ev = lambda i, ts: json.dumps({"id": i, "ts": ts, "doc": str(doc), "status": "done", "comments": [], "edits": [], "changes": [{"n": 1, "path": "#a", "what": "[s-" + i + "] 고침"}]}, ensure_ascii=False) + "\n"
    (d / "_review_events.jsonl").write_text(ev("old", "2026-12-07T22:00:00") + ev("aaa", "2026-12-07T23:41:00") + ev("bbb", "2026-12-07T23:50:00"), encoding="utf-8")
    get = lambda path: json.loads(urllib.request.urlopen(m.group(0).rstrip("/") + path, timeout=3).read())
    whats = [c["what"] for c in get("/changes")]
    assert whats == ["[s-aaa] 고침", "[s-bbb] 고침"], whats
    assert get("/status")["chg_rev"] == "aaa:1,bbb:1"
    (d / "_review_events.jsonl").unlink()
    with sync_playwright() as pw:
        b = pw.chromium.launch(); pg = b.new_page(viewport={"width": 1280, "height": 800}); pg.goto(m.group(0)); pg.wait_for_selector("#__rv_bar")
        w0 = pg.evaluate("document.body.getBoundingClientRect().right")
        assert pg.is_hidden("#__rv_feed") and pg.is_hidden("#__rv_feedbtn"), "말이 없는데 대화 창이 보인다"
        say("s-aaaa1111", "임대료 화면의 단추 순서를 바꾸는 중입니다."); say("s-other", "다른 문서의 말", to=d / "other.html"); say("s-bbbb2222", "어느 쪽을 위에 둘지 정해 주세요.", "q")
        open(feed, "a", encoding="utf-8").write('{"ts": "깨진 줄\n')   # JSON 이 아닌 줄은 건너뛴다
        pg.wait_for_selector("#__rv_feed .m", timeout=8000); time.sleep(.3)
        txt = pg.inner_text("#__rv_feedl")
        assert "s-aaaa1111" in txt and "단추 순서" in txt and "정해 주세요" in txt and "다른 문서" not in txt, txt
        assert pg.locator("#__rv_feed .m").count() == 2 and pg.locator("#__rv_feed .m.q").count() == 1
        assert pg.locator("#__rv_feed textarea, #__rv_feed input").count() == 0, "받기 전용 창에 입력칸이 있다"
        assert pg.evaluate("document.body.getBoundingClientRect().right") <= w0 - 300, "문서가 옆으로 밀리지 않고 창에 가려진다"
        pg.dblclick("#__rv_feed .m p"); pg.click("#__rv_feed .m p", button="right")
        assert pg.locator("#__rv_feed [contenteditable]").count() == 0 and pg.locator("#__rv_pop").count() == 0, "대화 창 안의 조작이 문서 편집·댓글로 새었다"
        pg.dblclick("#a"); pg.keyboard.type("!"); pg.click("h1"); pg.keyboard.press("Meta+s"); time.sleep(.8)
        saved = doc.read_text(encoding="utf-8")
        assert "!" in saved and "__rv_feed" not in saved and "data-rv-feed" not in saved and "단추 순서" not in saved, "저장한 파일에 대화 창이 섞였다"
        pg.wait_for_selector("#__rv_feed .m", timeout=8000)   # 저장으로 파일이 바뀌어 화면이 새로 고쳐진다
        pg.click("#__rv_feedx"); assert pg.is_hidden("#__rv_feed") and pg.evaluate("document.documentElement.hasAttribute('data-rv-feed')") is False
        say("s-aaaa1111", "원본에 합쳤습니다."); pg.wait_for_function("document.getElementById('__rv_feedbtn').textContent.indexOf('(1)')>0", timeout=8000)
        pg.click("#__rv_feedbtn"); assert pg.is_visible("#__rv_feed") and pg.locator("#__rv_feed .m").count() == 3
        feed.write_text("", encoding="utf-8"); say("s-cccc3333", "기록을 비운 뒤의 첫 말")   # 기록 파일이 지워지고 다시 시작돼도 새 말이 뜬다
        pg.wait_for_function("document.querySelectorAll('#__rv_feed .m').length===1", timeout=8000); assert "비운 뒤" in pg.inner_text("#__rv_feedl")
        # 열어 둔 채 새로 고쳐지면 문서의 스크립트가 돌기 전에 자리가 잡혀 있어야 한다. 뒤늦게 열리면 문서 폭이 바뀌어 보던 자리가 밀린다
        pg.add_init_script("addEventListener('DOMContentLoaded',function(){window.__early=[document.documentElement.hasAttribute('data-rv-feed'),document.documentElement.clientWidth]})")
        pg.reload(); pg.wait_for_selector("#__rv_feed .m", timeout=8000)
        early, w = pg.evaluate("window.__early"); assert early and w == pg.evaluate("document.documentElement.clientWidth") and pg.is_visible("#__rv_feed"), "새로 고친 뒤 대화 창 자리가 늦게 잡힌다"
        pg.click("#__rv_feedx"); pg.reload(); pg.wait_for_selector("#__rv_feedbtn", timeout=8000)
        assert pg.evaluate("window.__early")[0] is False and pg.is_hidden("#__rv_feed"), "접어 둔 대화 창이 새로 고친 뒤 열렸다"
        b.close()
    print("통과 — 말이 있을 때만 창이 뜸 · 이 문서의 말만 · 창 안 조작이 편집으로 새지 않음 · 저장 파일에 섞이지 않음 · 접으면 건수만 · 새로 고쳐도 열린 채")
finally:
    srv.terminate()
