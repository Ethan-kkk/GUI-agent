"""Search -> click first note -> observe interactions."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from manual_agent.browser_tool import BrowserTool, BrowserToolConfig


async def main() -> None:
    log = []

    def L(s: str) -> None:
        log.append(s)
        print(s, flush=True)

    bt = BrowserTool(
        BrowserToolConfig(
            headless=False,
            user_data_dir=ROOT / ".browser-data" / "manual-agent",
            default_timeout_ms=15000,
        )
    )
    await bt.start()
    page = bt.page
    try:
        url = (
            "https://www.xiaohongshu.com/search_result?keyword=%E6%B7%B1%E5%9C%B3%E4%B8%AD%E5%AD%A6"
            "&source=web_search_result_notes&type=51"
        )
        await bt.open_page(url)
        await asyncio.sleep(3)
        await bt._wait_for_dom_stable(4.0)
        snap = await bt.observe(max_text_chars=35000, max_elements=250)
        L(f"search elements={len(snap.get('elements') or [])}")

        pick = None
        for e in snap.get("elements") or []:
            href = (e.get("href") or "")
            text = (e.get("text") or "").strip()
            if not text or len(text) < 6:
                continue
            if "ICP" in text or "备案" in text or "沪" in text:
                continue
            if href.startswith("/search") or "user/profile" in href:
                continue
            if e.get("tag") == "A" or href:
                pick = e
                break
        if not pick:
            for e in snap.get("elements") or []:
                if len((e.get("text") or "")) > 12:
                    pick = e
                    break
        if not pick:
            L("no pick")
            return

        L(f"pick text={pick.get('text','')[:50]} href={pick.get('href','')[:70]} sel={pick.get('selector')}")
        before = page.url
        n_pages = len(bt.context.pages)
        await bt.click_element(pick["selector"])
        await bt._maybe_switch_to_new_tab(n_pages, before)
        await asyncio.sleep(1.5)
        await bt._wait_for_dom_stable(5.0)
        L(f"after click url={page.url}")

        snap2 = await bt.observe(max_text_chars=50000, max_elements=300)
        st = snap2.get("snapshot_text") or ""
        Path(ROOT / "logs/xhs_note_snapshot.txt").write_text(st, encoding="utf-8")
        L(f"note n_el={len(snap2.get('elements') or [])}")

        for kw in ("点赞", "收藏", "评论", "like-wrapper", "collect-wrapper", "chat-wrapper", "赞", "藏"):
            L(f"  kw {kw}: {kw in st}")

        clicks = [
            ln.strip()
            for ln in st.split("\n")
            if "clickable" in ln
            and any(k in ln for k in ("like", "collect", "chat", "赞", "藏", "评", "comment", "engage"))
        ]
        L(f"interaction clickable: {len(clicks)}")
        for c in clicks[:25]:
            L(f"  {c[:160]}")

        vp = await page.evaluate("() => ({w: innerWidth, h: innerHeight})")
        els = snap2.get("elements") or []
        for i, e in enumerate(els):
            r = e.get("rect") or {}
            x = r.get("x", 0)
            t = (e.get("text") or "")
            if x > vp["w"] * 0.4 and (t or "like" in str(e).lower()):
                if any(k in (t + str(e)).lower() for k in ("like", "赞", "藏", "评", "collect")) or (
                    t.isdigit() and len(t) < 8
                ):
                    L(f"  cand[{i}] t={t[:30]} x={x} sel={e.get('selector')}")

        for i, e in enumerate(els[:60]):
            L(f"doc[{i}] {e.get('tag')} t={str(e.get('text',''))[:28]} x={(e.get('rect') or {}).get('x')}")

        like_idx = next(
            (i for i, e in enumerate(els) if "like" in (e.get("text") or "").lower() or "赞" in (e.get("text") or "")),
            None,
        )
        if like_idx is None:
            for i, e in enumerate(els):
                line_hint = str(e)
                if "like" in line_hint.lower():
                    like_idx = i
                    break
        L(f"like_idx={like_idx} in_first_50={like_idx is not None and like_idx < 50}")

        Path(ROOT / "logs/xhs_note_research.txt").write_text("\n".join(log), encoding="utf-8")
    finally:
        await bt.close()


if __name__ == "__main__":
    asyncio.run(main())