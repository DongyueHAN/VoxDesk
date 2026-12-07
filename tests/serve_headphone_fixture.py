"""Isolated browser fixture: real audio providers with a deterministic local LLM.

Model files stay outside Git. Set the normal VOXDESK_TURN_* / ESPEAK_DATA_PATH
environment as needed; --model-root can reuse another local VoxDesk checkout.
Only the controlled test WAV should be supplied to this service.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-root', type=Path, default=ROOT)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8820)
    args = parser.parse_args()
    import paths
    paths.ASR_MODEL_DIR = args.model_root / 'audio/models/sherpa-onnx-streaming-paraformer-bilingual-zh-en'
    paths.VAD_MODEL = args.model_root / 'audio/models/silero_vad.onnx'
    paths.PIPER_MODEL = args.model_root / 'tts/models/zh_CN-huayan-medium.onnx'
    paths.ENV_FILES = []  # Fixture never needs a cloud credential.
    import server
    from providers import Reply
    from store import ConversationStore

    class ScriptedLLM:
        def complete(self, messages, **kwargs):
            trace = ROOT / 'out/headphone-work/llm-context.jsonl'
            trace.parent.mkdir(parents=True, exist_ok=True)
            with trace.open('a', encoding='utf-8') as file:
                file.write(json.dumps(messages, ensure_ascii=False) + '\n')
            return Reply(text='这是耳机插话测试中的完整回答。我会继续说明这个问题，您可以随时说出新的请求。', model='local-scripted-test')

    server.app()._llm_provider = ScriptedLLM()
    server.app().store = ConversationStore(ROOT / 'out/headphone-test-data/chats', ROOT / 'out/headphone-test-data/archive')
    sys.argv = [sys.argv[0], '--host', args.host, '--port', str(args.port)]
    return server.main()


if __name__ == '__main__':
    raise SystemExit(main())
