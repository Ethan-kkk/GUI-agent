"""Empirical: what observe captures vs what Planner LLM actually receives."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from manual_agent.agent import Agent
from manual_agent.browser_tool import BrowserTool, BrowserToolConfig
from manual_agent.planner import Planner


async def main() -> None:
    out_dir = ROOT / "logs" / "observe_diagnose"
    out_dir.mkdir(parents=True, exist_ok=True)
    log: list[str] = []

    def L(s: str) -> None:
        log.append(s)
        print(s, flush=True)

    EXEC_MAX_TEXT = 6000
    EXEC_MAX_ELEMENTS = 120

    bt = BrowserTool(
        BrowserToolConfig(
            headless=False,
            user_data_dir=ROOT / ".browser-data" / "manual-agent",
            default_timeout_ms=90000,
        )
    )
    planner = Planner()
    agent_stub = Agent.__new__(Agent)

    await bt.start()
    page = bt.page
    try:
        search_url = (
            "https://www.xiaohongshu.com/search_result?keyword=%E6%B7%B1%E5%9C%B3%E4%B8%AD%E5%AD%A6"
            "&source=web_search_result_notes&type=51"
        )
        L("=== 1) open search ===")
        try:
            await bt.open_page(search_url, wait_until="commit", timeout_ms=90000)
        except Exception as e:
            L(f"goto warning: {str(e)[:200]}")
        await asyncio.sleep(2)
        await bt._wait_for_dom_stable(4.0)
        L(f"url={page.url}")

        snap_search = await bt.observe(
            max_text_chars=EXEC_MAX_TEXT, max_elements=EXEC_MAX_ELEMENTS
        )
        _dump_observe("search", snap_search, EXEC_MAX_TEXT, EXEC_MAX_ELEMENTS, out_dir, L)

        pick = None
        for e in snap_search.get("elements") or []:
            href = (e.get("href") or "")
            text = (e.get("text") or "").strip()
            if len(text) < 8:
                continue
            if any(
                m in text
                for m in ("ICP", "备案", "营业执照", "许可证", "举报", "公网安备")
            ):
                continue
            if "beian" in href or "miit.gov" in href:
                continue
            if href.startswith("/search_result/") and "xsec_token" in href:
                pick = e
                break
        if not pick:
            for e in snap_search.get("elements") or []:
                href = (e.get("href") or "")
                text = (e.get("text") or "").strip()
                if len(text) < 10 or "search_result" not in href:
                    continue
                if any(m in text for m in ("ICP", "备案")):
                    continue
                pick = e
                break
        if not pick:
            L("no note pick — abort detail")
            return

        L(f"=== 2) click note: {pick.get('text','')[:40]} ===")
        before = page.url
        n_pages = len(bt.context.pages)
        await bt.click_element(pick["selector"])
        await bt._maybe_switch_to_new_tab(n_pages, before)
        await asyncio.sleep(1)
        await bt._wait_for_dom_stable(5.0)
        L(f"detail url={page.url}")

        snap_detail = await bt.observe(
            max_text_chars=EXEC_MAX_TEXT, max_elements=EXEC_MAX_ELEMENTS
        )
        _dump_observe("detail_cli", snap_detail, EXEC_MAX_TEXT, EXEC_MAX_ELEMENTS, out_dir, L)

        snap_full = await bt.observe(max_text_chars=80000, max_elements=300)
        full_text = snap_full.get("snapshot_text") or ""
        (out_dir / "detail_snapshot_full.txt").write_text(full_text, encoding="utf-8")

        engage_lines = [
            ln
            for ln in full_text.split("\n")
            if "engage-bar" in ln
            or (
                "like-wrapper" in ln
                and "interactions" not in ln
                and "footer" not in ln
            )
        ]
        L(f"full snapshot chars={len(full_text)} engage-ish lines={len(engage_lines)}")
        for ln in engage_lines[:8]:
            L(f"  FULL: {ln[:140]}")

        page_state = agent_stub._snapshot_to_page_state(snap_detail)  # type: ignore
        llm_page = planner._build_page_text(page_state)
        (out_dir / "planner_page_state.txt").write_text(llm_page, encoding="utf-8")
        L(f"=== 3) Planner _build_page_text (len={len(llm_page)}) ===")
        L(llm_page[:2500])
        if len(llm_page) > 2500:
            L("... full -> logs/observe_diagnose/planner_page_state.txt")

        iels = page_state.get("interactive_elements") or []
        L(
            f"page_state interactive_elements={len(iels)} "
            "(planner omits list when snapshot_text non-empty)"
        )
        for e in iels[:12]:
            L(
                f"  #{e.get('index')} text={e.get('text')!r} "
                f"class_hint={e.get('class_hint','')[:55]}"
            )

        vp = await page.evaluate(
            """() => {
          const vw = innerWidth, vh = innerHeight;
          const fixed = [];
          document.querySelectorAll('*').forEach(el => {
            const s = getComputedStyle(el);
            if (s.position !== 'fixed' && s.position !== 'sticky') return;
            const r = el.getBoundingClientRect();
            if (r.width < 20 || r.height < 20) return;
            const t = (el.innerText||'').trim().slice(0,40);
            const cls = (el.className||'').toString().slice(0,80);
            if (t.length > 200) return;
            fixed.push({x:r.x,y:r.y,w:r.w,h:r.h,t,cls,tag:el.tagName});
          });
          return {vw,vh,fixed:fixed.slice(0,40)};
        }"""
        )
        L(
            f"viewport {vp.get('vw')}x{vp.get('vh')} "
            f"fixed/sticky sample={len(vp.get('fixed') or [])}"
        )
        for f in (vp.get("fixed") or [])[:12]:
            L(
                f"  {f.get('tag')} x={f.get('x'):.0f} y={f.get('y'):.0f} "
                f"t={f.get('t')!r} cls={str(f.get('cls',''))[:45]}"
            )

        sorted_els = bt._last_elements
        for i, e in enumerate(sorted_els[:EXEC_MAX_ELEMENTS]):
            ch = (e.get("class_hint") or "") + (e.get("text") or "")
            if "engage" in ch.lower() or (
                "like-wrapper" in ch and "interactions" not in ch
            ):
                L(
                    f"top-{EXEC_MAX_ELEMENTS} sorted[{i}]: "
                    f"text={e.get('text')!r} class_hint={e.get('class_hint','')[:60]}"
                )

    finally:
        await bt.close()

    (out_dir / "diagnose_log.txt").write_text("\n".join(log), encoding="utf-8")


def _dump_observe(label, snap, max_text, max_el, out_dir, L):
    st = snap.get("snapshot_text") or ""
    truncated_body = st[:max_text]
    (out_dir / f"{label}_snapshot_first{max_text}.txt").write_text(
        truncated_body, encoding="utf-8"
    )
    (out_dir / f"{label}_snapshot_full.txt").write_text(st, encoding="utf-8")
    iels = snap.get("interactive_elements") or []
    L(
        f"[{label}] full_chars={len(st)} trunc={max_text} "
        f"n_reg={len(snap.get('elements') or [])} iels={len(iels)}"
    )
    L(truncated_body[:800])
    for k in ("engage-bar", "like-wrapper", "说点什么", "共"):
        L(f"  kw '{k}' full={k in st} first{max_text}={k in truncated_body}")
    for e in iels[:12]:
        L(
            f"    #{e.get('index')} text={str(e.get('text',''))[:22]!r} "
            f"class={e.get('class_hint','')[:40]}"
        )


if __name__ == "__main__":
    asyncio.run(main())