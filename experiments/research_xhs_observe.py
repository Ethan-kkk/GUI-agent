"""Empirical research: XHS observe vs fill vs click alignment."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from manual_agent.browser_tool import BrowserTool, BrowserToolConfig


def _log(msg: str) -> None:
    print(msg, flush=True)
    (ROOT / "logs" / "xhs_research_out.txt").open("a", encoding="utf-8").write(msg + "\n")


async def main() -> None:
    out_path = ROOT / "logs" / "xhs_research_out.txt"
    out_path.write_text("", encoding="utf-8")

    bt = BrowserTool(
        BrowserToolConfig(
            headless=False,
            user_data_dir=ROOT / ".browser-data" / "manual-agent",
            default_timeout_ms=12000,
        )
    )
    await bt.start()
    page = bt.page
    try:
        await bt.open_page("https://www.xiaohongshu.com/explore")
        await asyncio.sleep(2.5)
        snap = await bt.observe(max_text_chars=25000, max_elements=150)

        _log(f"HOME url={snap['url']} elements={len(snap.get('elements') or [])}")

        for sel_name in ("#search-input-in-feeds", "textarea[name='aiSearchTextarea']", "#search-input"):
            loc = page.locator(sel_name).first
            try:
                cnt = await loc.count()
                vis = await loc.is_visible() if cnt else False
                box = await loc.bounding_box() if vis else None
                _log(f"selector {sel_name} count={cnt} visible={vis} box={box}")
            except Exception as ex:
                _log(f"selector {sel_name} err={ex}")

        feeds_sel = "#search-input-in-feeds"
        try:
            await bt.fill(feeds_sel, "深圳中学", timeout_ms=8000)
            _log("fill #search-input-in-feeds OK")
        except Exception as ex:
            _log(f"fill feeds FAIL {str(ex)[:300]}")

        try:
            info = await bt.click_element(feeds_sel)
            _log(f"CDP click feeds {info}")
            cdp = await bt._get_cdp()
            await cdp.send("Input.insertText", {"text": "深圳中学"})
            await bt.press("Enter")
            await asyncio.sleep(2)
            _log(f"after enter url={page.url}")
        except Exception as ex:
            _log(f"feeds CDP+enter FAIL {ex}")

        if "search_result" not in page.url:
            url = (
                "https://www.xiaohongshu.com/search_result?keyword=%E6%B7%B1%E5%9C%B3%E4%B8%AD%E5%AD%A6"
                "&source=web_search_result_notes&type=51"
            )
            await bt.open_page(url)
            await asyncio.sleep(2.5)

        before_url = page.url
        snap2 = await bt.observe(max_text_chars=30000, max_elements=200)
        _log(f"SEARCH url={before_url} elements={len(snap2.get('elements') or [])}")

        note_el = None
        for e in snap2.get("elements") or []:
            href = e.get("href") or ""
            if "/explore/" in href and "xsec" not in href and len(href) > 15:
                note_el = e
                break
        if not note_el:
            for e in snap2.get("elements") or []:
                href = e.get("href") or ""
                if href.startswith("/explore/") or "/explore/" in href:
                    note_el = e
                    break

        if note_el:
            sel = note_el.get("selector")
            href = note_el.get("href") or ""
            _log(f"note candidate text={note_el.get('text','')[:40]} href={href[:80]} sel={sel}")
            n_pages = len(bt.context.pages)
            info = await bt.click_element(sel)
            await bt._maybe_switch_to_new_tab(n_pages, before_url)
            if page.url == before_url and href:
                full = href if href.startswith("http") else "https://www.xiaohongshu.com" + href.split("?")[0]
                if "xsec_token" in page.url or "/explore/" not in page.url:
                    pass
                await bt.open_page(page.url if "/explore/" in page.url else full)
            await asyncio.sleep(1)
            await bt._wait_for_dom_stable(4.0)
        else:
            _log("no note link with /explore/ in href from snapshot")

        snap3 = await bt.observe(max_text_chars=40000, max_elements=250)
        _log(f"NOTE url={snap3['url']} elements={len(snap3.get('elements') or [])}")

        st = snap3.get("snapshot_text") or ""
        (ROOT / "logs" / "xhs_research_snapshot.txt").write_text(st, encoding="utf-8")

        for kw in ("点赞", "收藏", "评论", "like-wrapper", "collect", "chat-wrapper"):
            _log(f"kw {kw} in snapshot: {kw in st or kw.lower() in st.lower()}")

        interaction_lines = []
        for line in st.split("\n"):
            low = line.lower()
            if "clickable" in low and any(
                k in low for k in ("like", "collect", "chat", "赞", "藏", "评", "comment")
            ):
                interaction_lines.append(line.strip()[:160])
        _log(f"interaction clickable lines: {len(interaction_lines)}")
        for line in interaction_lines[:15]:
            _log(f"  {line}")

        vp = await page.evaluate("() => ({w: innerWidth, h: innerHeight})")
        in_vp = []
        for e in snap3.get("elements") or []:
            r = e.get("rect") or {}
            x, y, w, h = r.get("x", 0), r.get("y", 0), r.get("w", 0), r.get("h", 0)
            cx, cy = x + w / 2, y + h / 2
            if 0 <= cx < vp["w"] and 0 <= cy < vp["h"] and w > 5 and h > 5:
                in_vp.append(e)
        _log(f"in_viewport {len(in_vp)} / {len(snap3.get('elements') or [])}")

        right_panel = [e for e in in_vp if (e.get("rect") or {}).get("x", 0) > vp["w"] * 0.45]
        _log(f"right_half_viewport elements: {len(right_panel)}")
        for e in right_panel[:12]:
            _log(f"  R: text={str(e.get('text',''))[:30]} rect={e.get('rect')} sel={e.get('selector')}")

        first50 = (snap3.get("elements") or [])[:50]
        _log(f"first50 registered vs in_vp: {sum(1 for e in first50 if e in in_vp)} (identity may differ)")

        doc_order_like = []
        for e in snap3.get("elements") or []:
            t = (e.get("text") or "")
            cls_line = ""
            if e.get("id") is not None:
                pass
            doc_order_like.append(e)
        for i, e in enumerate(doc_order_like[:5]):
            _log(f"doc_order[{i}] {e.get('tag')} {str(e.get('text',''))[:25]} rect={e.get('rect')}")

        for i, e in enumerate(doc_order_like):
            r = e.get("rect") or {}
            if r.get("x", 0) > vp["w"] * 0.5 and any(
                c.isdigit() for c in (e.get("text") or "")
            ):
                _log(f"right+numeric[{i}] text={e.get('text')} rect={r} sel={e.get('selector')}")
                if len([x for x in [1] if True]) > 20:
                    break
        shown = 0
        for i, e in enumerate(doc_order_like):
            r = e.get("rect") or {}
            if r.get("x", 0) > vp["w"] * 0.5:
                tx = e.get("text") or ""
                if tx or e.get("aria_label"):
                    _log(f"right_panel[{i}] text={tx[:40]} aria={e.get('aria_label')} rect={r}")
                    shown += 1
                    if shown >= 15:
                        break

    finally:
        await bt.close()


if __name__ == "__main__":
    asyncio.run(main())