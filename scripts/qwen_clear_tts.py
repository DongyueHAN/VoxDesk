"""Local Qwen3-TTS server for the selected clear voice."""

import argparse
import json
import wave
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path

import numpy as np
from mlx_audio.tts.utils import load_model

REFERENCE_TEXT = "你回来啦。今天想聊点什么？不着急，慢慢说，我在听。"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18836)
    args = parser.parse_args()

    model = load_model(args.model)
    if model.config.tts_model_type != "base":
        raise ValueError("The clear voice requires a Qwen3-TTS Base checkpoint.")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/health":
                self.send_error(404)
                return
            self.respond(b'{"voice":"clear"}', "application/json")

        def do_POST(self) -> None:
            if self.path != "/tts":
                self.send_error(404)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 32768:
                    raise ValueError
                text = json.loads(self.rfile.read(size))["text"]
                if not isinstance(text, str) or not 0 < len(text.strip()) <= 1000:
                    raise ValueError
            except (ValueError, TypeError, KeyError, UnicodeDecodeError):
                self.send_error(400, "Expected a non-empty text field (max 1000 characters)")
                return

            try:
                clips = list(model.generate(
                    text=text.strip(),
                    ref_audio=str(args.reference),
                    ref_text=REFERENCE_TEXT,
                    lang_code="Chinese",
                    max_tokens=2048,
                ))
                rate = clips[0].sample_rate
                audio = np.concatenate([np.asarray(clip.audio).reshape(-1) for clip in clips])
                if not audio.size or not np.isfinite(audio).all():
                    raise ValueError("No valid audio")
                pcm = np.rint(np.clip(audio, -1, 1) * 32767).astype("<i2")
                buffer = BytesIO()
                with wave.open(buffer, "wb") as wav:
                    wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
                    wav.writeframes(pcm.tobytes())
            except Exception as exc:
                print(f"Clear voice synthesis failed: {type(exc).__name__}", flush=True)
                self.send_error(500, "Clear voice synthesis failed")
                return
            self.respond(buffer.getvalue(), "audio/wav")

        def respond(self, body: bytes, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        print(f"Qwen clear voice ready at http://127.0.0.1:{args.port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
