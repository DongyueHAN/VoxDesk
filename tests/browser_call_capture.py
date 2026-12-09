"""Optional browser acceptance: real WebAudio/WS + synthetic mic and fake models.

Install Playwright with a Chromium runtime; optional VOX_BROWSER_BINARY can use
a local Chromium binary. Run this module directly from the repository root.
"""
from array import array
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import wave
from unittest.mock import patch
from zipfile import ZipFile

from playwright.sync_api import sync_playwright

from test_call_endpoint import TestManager
from test_call_session import FakeApp, FakeVAD
import call_ws
import paths


class Handler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/static/"):
            self.path = self.path[7:]
        super().do_GET()

    def log_message(self, *args):
        pass


def fixture(file):
    rate = 48000
    voice = array("h", (12500 if i % 160 < 80 else -12500 for i in range(rate // 2)))
    silence = array("h", [0]) * (rate * 2)
    with wave.open(str(file), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes((voice + silence + voice + silence * 5).tobytes())


def main():
    root = Path(__file__).resolve().parents[1]
    origin_server = ThreadingHTTPServer(("127.0.0.1", 0),
                                        partial(Handler, directory=str(root / "static")))
    threading.Thread(target=origin_server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{origin_server.server_port}"
    app = FakeApp(sentences=("测试语音。",), audio_s=0.04)
    app.turns = TestManager()
    try:
        with tempfile.TemporaryDirectory() as tmp, patch.object(paths, "OUT_DIR", Path(tmp)), \
             patch.object(call_ws.call_session, "SileroVAD", side_effect=lambda *_, **__: FakeVAD()):
            audio = Path(tmp) / "synthetic.wav"
            fixture(audio)
            ws = call_ws.start(app, port=0, origins=[origin])
            try:
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=os.environ.get("VOX_BROWSER_BINARY"),
                        args=["--no-sandbox", "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
                              "--autoplay-policy=no-user-gesture-required",
                              "--use-file-for-fake-audio-capture=" + str(audio)])
                    page = browser.new_page(accept_downloads=True)
                    page.add_init_script("""window.testMessages=[]; const BaseWS=WebSocket;
                        window.WebSocket=class extends BaseWS {
                          constructor(...args) {super(...args);
                            this.addEventListener('message',e=>window.testMessages.push(JSON.parse(e.data)));}
                        };""")
                    page.goto(f"{origin}/call.html?port={ws.socket.getsockname()[1]}")
                    assert not page.locator("#captureMark").is_visible()
                    options = page.locator("#endpointPolicy").inner_text()
                    assert "语音判断结束 · 耳机" in options and "冻结 B" not in options
                    page.locator("#captureButton").click()
                    page.locator("#captureTester").fill("T03")
                    page.locator("#captureArm").click()
                    assert "主动确认" in page.locator("#captureSetupStatus").inner_text()
                    page.locator("#captureConsent").check()
                    page.locator("#captureArm").click()
                    page.locator("#endpointPolicy").select_option("fixed1376")
                    page.locator("#dial").click()
                    page.wait_for_function("testMessages.filter(m => m.kind === 'endpoint_commit').length >= 2",
                                           timeout=18000)
                    page.locator("#captureMark").click()
                    page.locator("#hangup").click()
                    page.wait_for_function("testMessages.some(m => m.t === 'ended')")
                    page.locator("#captureButton").click()
                    page.locator("#captureRows").select_option(index=0)
                    page.locator("#captureBookmark").select_option("mark-1")
                    page.locator("#captureLabel").select_option("unfinished")
                    page.locator("#captureNote").fill("下午三点以后")
                    page.locator("#captureSaveLabel").click()
                    page.locator("#captureListenPair").click()
                    assert page.locator("#captureAudio").get_attribute("src").startswith("blob:")
                    with page.expect_download() as download:
                        page.locator("#captureZip").click()
                    with ZipFile(download.value.path()) as export:
                        assert export.testzip() is None
                        manifest = json.loads(export.read("manifest.json"))
                        events = [json.loads(line) for line in export.read("events.jsonl").splitlines()]
                        assert manifest["turns"][0]["feedback"]["intended_utterance"] == "下午三点以后"
                        assert manifest["turns"][1]["feedback"] is None
                        assert manifest["turns"][0]["end_sample"] == manifest["turns"][1]["start_sample"]
                        assert manifest["bookmarks"][0]["mic_sample"] > manifest["turns"][1]["end_sample"]
                        assert any(e["type"] == "audio_scheduled" for e in events)
                        assert all("pcm" not in e for e in events)
                        for row in manifest["turns"]:
                            if row["audio"]:
                                with export.open(row["audio"]) as wav, wave.open(wav) as w:
                                    assert w.getframerate() == 16000
                                    assert w.getnframes() == row["end_sample"] - row["start_sample"]
                    assert page.locator("#captureZipConfirm").is_visible()
                    page.locator("#captureZipConfirm").click()
                    assert "已确认" in page.locator("#captureStatus").inner_text()
                    browser.close()
                    print("Browser capture, two turns, delayed first-turn label, pair listen, ZIP/WAV verified.")
            finally:
                ws.shutdown()
    finally:
        origin_server.shutdown()
        app.turns.close()


if __name__ == "__main__":
    main()
