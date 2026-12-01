"""可选浏览器回归：pip install playwright 后运行。"""
import os
from playwright.sync_api import sync_playwright

BASE = os.environ.get("QQM_TEST_BASE", "http://127.0.0.1:8770")
with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True,
                                args=["--autoplay-policy=no-user-gesture-required"])
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(BASE, timeout=30000)
    page.wait_for_timeout(6000)
    for view in ["daily", "square", "toplists", "radio", "my-playlists", "favorites", "recent", "queue", "discover"]:
        page.click(f".nav-item[data-view='{view}']")
        page.wait_for_timeout(3000)
        assert page.locator(".error").count() == 0, view
        print("VIEW", view, "OK")
    page.fill("#searchInput", "七里香")
    page.press("#searchInput", "Enter")
    page.wait_for_timeout(3500)
    page.locator(".song-row").first.locator(".song-main").click()
    page.wait_for_timeout(6500)
    assert page.evaluate("audio.currentTime > 0")
    page.click("#nowPlaying")
    page.wait_for_timeout(1200)
    assert page.locator(".lyric-line").count() > 0
    print("PLAY", page.evaluate("({time:audio.currentTime,duration:audio.duration})"))
    page.select_option("#qualitySelect", "320")
    page.wait_for_timeout(4000)
    assert "320" in page.locator("#qualityBadge").inner_text()
    page.click("#stageClose")
    page.reload()
    page.wait_for_timeout(3000)
    assert page.evaluate("JSON.parse(localStorage.getItem('queue')||'[]').length") > 0
    mobile = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True)
    mobile.goto(BASE, timeout=30000)
    mobile.wait_for_timeout(3000)
    assert mobile.locator(".mobile-nav").is_visible()
    assert not errors, errors
    print("PASS")
    browser.close()
