"""Render docs/portfolio/portfolio.html to PDF + per-slide PNGs (2x) and report overflow.

usage: uv run --no-project --with playwright python scripts/demo/render_portfolio.py HTML PDF PNG_DIR
Set CHROMIUM_PATH to use a specific Chromium build.
"""
import os
import json, sys
from pathlib import Path
from playwright.sync_api import sync_playwright

html = Path(sys.argv[1]).resolve()
pdf = Path(sys.argv[2]).resolve()
png_dir = Path(sys.argv[3]).resolve()
png_dir.mkdir(parents=True, exist_ok=True)

CHECK = r"""
() => {
  const out = [];
  document.querySelectorAll('.slide').forEach((s, i) => {
    const sr = s.getBoundingClientRect();
    const issues = [];
    s.querySelectorAll('*').forEach(el => {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) return;
      if (el.closest('svg') && el.tagName !== 'svg') return;
      if (el.closest('.shot .inner')) return;
      if (r.right > sr.right + 0.5 || r.bottom > sr.bottom + 0.5 || r.left < sr.left - 0.5)
        issues.push(`out-of-slide <${el.tagName.toLowerCase()} class=${el.className}> ${el.textContent.trim().slice(0,30)}`);
      const cs = getComputedStyle(el);
      if ((el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1)
          && cs.overflow !== 'visible' && !el.classList.contains('slide') && !el.classList.contains('shot'))
        issues.push(`clipped <${el.tagName.toLowerCase()} class=${el.className}>`);
    });
    // footer overlap with content
    const ft = s.querySelector('.ft').getBoundingClientRect();
    let maxBottom = 0;
    s.querySelectorAll(':scope > *:not(.ft)').forEach(c => { maxBottom = Math.max(maxBottom, c.getBoundingClientRect().bottom); });
    out.push({slide: i + 1, contentBottom: Math.round(maxBottom - sr.top), footerTop: Math.round(ft.top - sr.top), issues: issues.slice(0, 15)});
  });
  const imgs = [...document.images].map(im => ({src: im.getAttribute('src'), ok: im.complete && im.naturalWidth > 0}));
  return {slides: out, imgs};
}
"""

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None, headless=True)
    pg = b.new_page(viewport={"width": 1280, "height": 720}, device_scale_factor=2)
    pg.goto(html.as_uri())
    pg.wait_for_load_state("networkidle")
    pg.evaluate("document.fonts.ready")
    print(json.dumps(pg.evaluate(CHECK), ensure_ascii=False, indent=1))
    for i, s in enumerate(pg.query_selector_all(".slide"), 1):
        s.screenshot(path=str(png_dir / f"slide{i}.png"))
    pg.emulate_media(media="print")
    pg.pdf(path=str(pdf), width="1280px", height="720px", print_background=True,
           margin={"top": "0", "right": "0", "bottom": "0", "left": "0"}, prefer_css_page_size=True)
    b.close()
print("pdf:", pdf, pdf.stat().st_size // 1024, "KB")
