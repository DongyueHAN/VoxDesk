"""One existing recording through real paced HTTP input; optional real chat/TTS."""
import argparse
import json
from pathlib import Path
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import wave


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8801")
    parser.add_argument("--wav", type=Path, required=True)
    parser.add_argument("--policy", choices=("fixed1376", "frozenB"), required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--chat", action="store_true")
    parser.add_argument("--extra-silence-ms", type=int, default=0,
                        help="Explicit synthetic test silence after the recording; never an EOF flush")
    args = parser.parse_args()
    def post(path, body, headers=None):
        if headers is None:
            body = json.dumps(body).encode()
            headers = {"Content-Type": "application/json"}
        with urlopen(Request(args.url+path, data=body, headers=headers), timeout=45) as response:
            return json.load(response)
    started = time.perf_counter()
    turn = post("/api/turn/start", {"policy": args.policy})
    origin = time.perf_counter()
    count = 0
    with wave.open(str(args.wav), "rb") as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000,1,2)
        total = wav.getnframes()
        extra = max(0, args.extra_silence_ms//32)
        while turn["phase"] == "listening":
            raw = wav.readframes(512)
            if len(raw) != 1024:
                if extra <= 0:
                    break
                raw = bytes(1024)
                extra -= 1
            count += 1
            time.sleep(max(0, origin + count*.032-time.perf_counter()))
            turn = post("/api/turn/audio", raw, {
                "Content-Type": "application/octet-stream", "X-Turn-Id": turn["turn_id"],
                "X-Sequence": str(count), "X-Sent-Ms": str((time.perf_counter()-origin)*1000),
            })
    if turn["phase"] == "listening":
        turn = post("/api/turn/status", {"turn_id": turn["turn_id"]})
    evidence = dict(policy=args.policy, source=str(args.wav), total_samples=total,
                    artificial_extra_silence_ms=args.extra_silence_ms,
                    sent_frames=count, tail_samples=total%512, turn=turn,
                    wall_seconds=time.perf_counter()-started, microphone=False)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    if turn["phase"] == "submitted" and args.chat:
        evidence["chat"] = post("/api/chat", {"turn_id": turn["turn_id"],
            "text": "THIS_MUST_BE_REPLACED_BY_DECISION_TEXT", "speak": True, "web": False})
        chat = evidence["chat"]
        with urlopen(args.url+"/api/chats/"+chat["conversation_id"]) as response:
            stored = json.load(response)
        user = stored["messages"][-2]
        assert user["text"] == turn["first"]["text"]
        assert user["auto_turn"]["audio_cutoff_ms"] == turn["first"]["audio_cutoff_ms"]
        assert chat["reply"] and chat["audio"] and not chat["tts_error"]
        with urlopen(args.url+chat["audio"]) as response:
            audio = response.read()
        assert audio[:4] == b"RIFF"
        evidence["chat_checks"] = dict(stored_action_text=True, trace_saved=True, wav_bytes=len(audio))
        try:
            post("/api/chat", {"turn_id": turn["turn_id"], "text": "duplicate", "speak": False, "web": False})
            raise AssertionError("duplicate claim allowed")
        except HTTPError as exc:
            assert exc.code == 409
            evidence["chat_checks"]["duplicate_status"] = exc.code
    elif turn["phase"] == "listening":
        post("/api/turn/cancel", {"turn_id": turn["turn_id"]})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(dict(policy=args.policy, phase=turn["phase"], error=turn["error"],
                         cutoff_ms=(turn["first"] or {}).get("audio_cutoff_ms"),
                         reason=(turn["first"] or {}).get("reason"), evidence=str(args.out)), ensure_ascii=False))


if __name__ == "__main__":
    main()
