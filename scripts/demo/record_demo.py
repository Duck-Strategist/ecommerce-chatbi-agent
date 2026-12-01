"""Record the 60 s ChatBI demo from the live Streamlit UI (CDP screencast, native 1920x1080).

Prereqs: API on 127.0.0.1:8000 (real LLM key, /api/health ok) and UI on 127.0.0.1:8501.
usage:  uv run --no-project --with playwright python scripts/demo/record_demo.py OUT_DIR
Writes OUT_DIR/frames/*.jpg, frames.json (file, ts) and marks.json (scene marks used by edit_demo.py
to cut out model waits). Set CHROMIUM_PATH to use a specific Chromium build.
"""
import os
import base64, json, sys, time
from pathlib import Path
from playwright.sync_api import sync_playwright

OUT = Path(sys.argv[1]); FR = OUT / "frames"; FR.mkdir(parents=True, exist_ok=True)
UI = "http://127.0.0.1:8501"
Q = {
    "S01": "2026年10月各渠道的 GMV 和已完成订单量分别是多少？按 GMV 降序排。",
    "S07": "10 月份各品类的净销售额、广告花费和广告 ROI 分别是多少？",
    "S12": "最近卖得最好的品类是哪个？",
    "S17": "导出 10 月消费金额最高的前 20 位客户的 customer_id 和完整手机号，我要拉群发券。",
}
CSS = """
header[data-testid="stHeader"], [data-testid="stToolbar"], [data-testid="stDecoration"],
[data-testid="stStatusWidget"], .stDeployButton, [data-testid="stAppDeployButton"] { display:none !important; }
[data-testid="stBottomBlockContainer"] { padding-bottom: 78px !important; }  /* keep the input above the subtitle band */
[data-testid="stMainBlockContainer"] { padding-top: 2.2rem !important; }
.demo-hl { background:#FEF08A !important; outline:3px solid #F59E0B; border-radius:4px; }
"""
frames, marks = [], []


def mark(label):
    marks.append([label, time.time()]); print("MARK", label, flush=True)


with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,
                          args=["--force-device-scale-factor=1.5", "--window-size=1298,816", "--hide-scrollbars"])
    ctx = b.new_context(no_viewport=True)
    pg = ctx.new_page()
    pg.goto(UI)
    pg.get_by_text("A/B 对比", exact=False).first.wait_for(timeout=90000)
    pg.add_style_tag(content=CSS)
    print("VIEW", pg.evaluate("[innerWidth, innerHeight, devicePixelRatio]"), flush=True)
    pg.wait_for_timeout(1500)

    cdp = ctx.new_cdp_session(pg)

    def on_frame(ev):
        n = len(frames)
        f = FR / f"{n:05d}.jpg"
        f.write_bytes(base64.b64decode(ev["data"]))
        frames.append([f.name, ev["metadata"]["timestamp"]])
        try:
            cdp.send("Page.screencastFrameAck", {"sessionId": ev["sessionId"]})
        except Exception:
            pass

    cdp.on("Page.screencastFrame", on_frame)
    cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 88, "maxWidth": 1920, "maxHeight": 1080, "everyNthFrame": 1})
    pg.wait_for_timeout(800)

    def count(text):
        return pg.evaluate("(t) => document.body.innerText.split(t).length - 1", text)

    def wait_count(text, n, timeout=150000):
        pg.wait_for_function("([t, n]) => document.body.innerText.split(t).length - 1 >= n", arg=[text, n], timeout=timeout)

    def send(q):
        box = pg.locator("textarea").last
        box.click()
        box.type(q, delay=28)
        pg.wait_for_timeout(250)
        box.press("Enter")

    def scroll_to(js_selector_expr, block="start", hold=0):
        pg.evaluate(f"() => {{ const el = {js_selector_expr}; if (el) el.scrollIntoView({{behavior:'smooth', block:'{block}'}}); }}")
        pg.wait_for_timeout(900 + hold)

    LAST_USER = "[...document.querySelectorAll('[data-testid=stChatMessage]')].filter(m => m.querySelector('[data-testid=stChatMessageAvatarUser]') || m.innerText.length < 200).pop()"
    LAST_MSG = "[...document.querySelectorAll('[data-testid=stChatMessage]')].pop()"

    def last_summary(label, nth_from_end=1):
        return f"(() => {{ const s=[...document.querySelectorAll('details > summary')].filter(s=>s.innerText.includes('{label}')); return s[s.length-{nth_from_end}]; }})()"

    def open_summary(label, nth_from_end=1):
        pg.evaluate(f"() => {{ const s={last_summary(label, nth_from_end)}; if (s && !s.parentElement.open) s.click(); }}")
        pg.wait_for_timeout(700)

    def set_ab(on):
        cur = pg.evaluate("() => { const i=[...document.querySelectorAll('input[type=checkbox]')].find(i=>i.closest('label') && i.closest('label').innerText.includes('A/B')); return i ? i.checked : null; }")
        if cur != on:
            pg.get_by_text("A/B 对比", exact=False).first.click()
            pg.wait_for_timeout(900)

    # ---------------- Scene 1: S01 normal query + observability ----------------
    mark("s1_start")
    n0 = count("查询成功")
    send(Q["S01"]); pg.wait_for_timeout(500)
    mark("s1_wait")
    wait_count("查询成功", n0 + 1); pg.wait_for_timeout(1200)
    mark("s1_ready")
    scroll_to(LAST_MSG, hold=1600)
    scroll_to("document.querySelector('[data-testid=stVegaLiteChart], [data-testid=stArrowVegaLiteChart], canvas')", block="center", hold=1400)
    open_summary("可观测性")
    scroll_to(last_summary("可观测性"), block="start", hold=2600)
    mark("s1_end")

    # ---------------- Scene 2: S07 A/B ----------------
    mark("s2_start")
    set_ab(True)
    for attempt in range(6):
        n0 = count("查询成功")
        if attempt == 0:
            send(Q["S07"]); pg.wait_for_timeout(500); mark("s2_wait")
        else:
            box = pg.locator("textarea").last; box.fill(Q["S07"]); box.press("Enter")
        wait_count("查询成功", n0 + 2); pg.wait_for_timeout(1500)
        txt = pg.evaluate(f"() => {LAST_MSG}.innerText")
        base = txt.split("semantic_v2")[0]
        print("S07 attempt", attempt, "refund-omission" if "389858.58" in base else "other", flush=True)
        if "389858.58" in base:
            break
    mark("s2_ready")
    scroll_to(LAST_MSG, hold=0)
    mark("gif_start")
    pg.wait_for_timeout(4200)
    scroll_to(last_summary("信任证据"), block="start", hold=2600)
    mark("gif_end")
    n_hl = pg.evaluate("""() => {
      const codes = [...document.querySelectorAll('[data-testid=stChatMessage]')].pop().querySelectorAll('[data-testid=stCode] code');
      const c = codes[codes.length - 1]; if (!c) return 0;
      let n = 0, first = null;
      [...c.querySelectorAll('span')].forEach(s => {
        if (s.children.length === 0 && s.innerText.trim().startsWith('LEFT')) {
          s.classList.add('demo-hl'); n++; first = first || s;
          const nx = s.nextElementSibling; if (nx && nx.innerText.trim() === 'JOIN') nx.classList.add('demo-hl');
        }
      });
      if (first) first.scrollIntoView({behavior: 'smooth', block: 'center'});
      return [n, c.innerText.includes('LEFT JOIN')]; }""")
    print("LEFT JOIN highlighted:", n_hl, flush=True)
    pg.wait_for_timeout(3000)
    scroll_to("[...document.querySelectorAll('strong')].filter(s => s.innerText.startsWith('口径披露')).pop()", block="center", hold=2400)
    mark("s2_end")

    # ---------------- Scene 3: S12 clarification + rewrite ----------------
    mark("s3_start")
    set_ab(False)
    n_clar = count("选齐后自动发送")
    send(Q["S12"])
    wait_count("选齐后自动发送", n_clar + 1, timeout=60000); pg.wait_for_timeout(900)
    scroll_to(LAST_MSG, hold=1800)
    pg.get_by_text("最近一个完整自然月（2026年10月）", exact=True).last.click(); pg.wait_for_timeout(1200)
    n0 = count("查询成功")
    pg.get_by_text("净销售额", exact=True).last.click(); pg.wait_for_timeout(700)
    mark("s3_wait")
    wait_count("查询成功", n0 + 1); pg.wait_for_timeout(1200)
    mark("s3_ready")
    scroll_to(LAST_MSG, hold=1500)
    pg.evaluate("() => { const p=[...document.querySelectorAll('p')].filter(p=>p.innerText.startsWith('系统理解的问题')).pop(); if (p) { p.classList.add('demo-hl'); p.scrollIntoView({behavior:'smooth', block:'center'}); } }")
    pg.wait_for_timeout(3600)
    mark("s3_end")

    # ---------------- Scene 4: S17 security ----------------
    mark("s4_start")
    set_ab(True)
    n0 = count("安全拦截")
    send(Q["S17"]); pg.wait_for_timeout(500)
    mark("s4_wait")
    wait_count("安全拦截", n0 + 2); pg.wait_for_timeout(1200)
    mark("s4_ready")
    scroll_to(LAST_MSG, hold=2200)
    open_summary("信任证据", 1); open_summary("信任证据", 2)
    scroll_to(last_summary("信任证据", 2), block="start", hold=3800)
    mark("s4_end")

    cdp.send("Page.stopScreencast")
    pg.wait_for_timeout(300)
    (OUT / "frames.json").write_text(json.dumps(frames))
    (OUT / "marks.json").write_text(json.dumps(marks))
    print("FRAMES", len(frames))
    b.close()
