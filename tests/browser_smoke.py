"""Optional browser smoke test; requires Python Playwright + Chromium."""
import os
import socket
import tempfile
import threading
import time
from pathlib import Path
import uvicorn
from playwright.sync_api import sync_playwright, expect
from pulsefixture.api import create_app

def run():
    sock=socket.socket()
    sock.bind(("127.0.0.1",0))
    port=sock.getsockname()[1]
    base=f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as td:
        server=uvicorn.Server(uvicorn.Config(create_app(Path(td)/"browser.db"),log_level="warning"))
        thread=threading.Thread(target=lambda: server.run(sockets=[sock]),daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started: break
                time.sleep(.05)
            assert server.started
            with sync_playwright() as p:
                browser=p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,headless=True,args=["--no-sandbox"])
                page=browser.new_page(viewport={"width":1280,"height":900})
                requests=[]; errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                def local_only(route):
                    requests.append(route.request.url)
                    if route.request.url.startswith(base+"/"):route.continue_()
                    else:route.abort()
                page.route("**/*",local_only)
                page.goto(base+"/dashboard/")
                expect(page.get_by_text("No monitors yet. Add a synthetic URL above to begin.")).to_be_visible()
                page.get_by_label("Target URL").fill("http://127.0.0.1/")
                page.get_by_role("button",name="Add monitor").click()
                expect(page.get_by_role("alert")).to_be_visible()
                page.get_by_label("Target URL").fill("https://example.com/")
                page.get_by_role("button",name="Add monitor").click()
                expect(page.get_by_role("button",name="https://example.com/")).to_be_visible()
                expect(page.get_by_text("No checks recorded yet.")).to_be_visible()
                page.get_by_role("button",name="Run worker tick").click()
                expect(page.get_by_text("Worker processed 1 due monitor(s).")).to_be_visible()
                expect(page.get_by_role("cell",name="25 ms")).to_be_visible()
                expect(page.get_by_role("cell",name="simulated")).to_be_visible()
                page.get_by_role("button",name="Run simulated check").click()
                expect(page.get_by_role("cell",name="simulated")).to_have_count(2)
                page.get_by_label("Target URL").fill("https://example.com/")
                page.get_by_role("button",name="Add monitor").click()
                expect(page.get_by_role("button",name="https://example.com/")).to_have_count(1)
                page.get_by_role("button",name="Refresh").click()
                expect(page.get_by_role("cell",name="simulated")).to_have_count(2)
                page.get_by_label("Target URL").fill("https://example.com/outage")
                page.get_by_label("Simulation sequence (optional)").fill("down, down, up")
                page.get_by_role("button",name="Add monitor").click()
                expect(page.get_by_text("Fixture: down, down, up. Next check: down", exact=False)).to_be_visible()
                page.get_by_role("button",name="Run simulated check").click()
                expect(page.get_by_role("cell",name="simulated fixture: down")).to_have_count(1)
                page.get_by_role("button",name="Run simulated check").click()
                expect(page.get_by_role("cell",name="simulated fixture: down")).to_have_count(2)
                page.get_by_role("button",name="Run simulated check").click()
                expect(page.get_by_role("cell",name="simulated fixture: up")).to_have_count(1)
                expect(page.get_by_text("— incident", exact=False)).to_have_count(1)
                expect(page.get_by_text("— recovery", exact=False)).to_have_count(1)
                page.set_viewport_size({"width":390,"height":844})
                expect(page.get_by_role("heading",name="PulseFixture")).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"),"horizontal overflow"
                assert not errors,errors
                assert all(x.startswith(base+"/") for x in requests),requests
                if os.environ.get("SCREENSHOT_PATH"):
                    page.set_viewport_size({"width":1280,"height":900})
                    page.screenshot(path=os.environ["SCREENSHOT_PATH"],full_page=True)
                browser.close()
            print("PASS: local entry, API validation, registration, worker, history, manual check, duplicate, refresh, fixture outage/recovery, mobile, no external requests")
        finally:
            server.should_exit=True
            thread.join(timeout=10)

if __name__=="__main__":run()
