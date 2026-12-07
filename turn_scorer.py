"""Isolated, serial Smart Turn v3.2 runtime. JSON-lines IPC; no audio files."""
from __future__ import annotations

import base64
import atexit
import hashlib
import json
import os
import queue
from pathlib import Path
import subprocess
import sys
import threading
import time

EXPECTED_MODEL = "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f"


class SmartTurnProcess:
    def __init__(self):
        python = os.environ.get("VOXDESK_TURN_PYTHON", sys.executable)
        model = os.environ.get("VOXDESK_TURN_MODEL", str(Path(__file__).parent / "audio/models/smart-turn-v3.2-cpu.onnx"))
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PYTHONIOENCODING="utf-8")
        self.process = subprocess.Popen(
            [python, "-u", str(Path(__file__).resolve()), "--worker", model],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.responses = queue.Queue()
        def read_stdout():
            for line in self.process.stdout:
                self.responses.put(line)
            self.responses.put("")
        threading.Thread(target=read_stdout, daemon=True, name="turn-score-ipc").start()
        atexit.register(self.close)
        # Initialization runs before microphone capture, with a bounded wait.
        line = self._readline(30)
        try:
            ready = json.loads(line)
            if not ready.get("ready"):
                raise ValueError(ready.get("error", "模型未就绪"))
        except (ValueError, TypeError):
            self.close()
            raise ValueError("动态话轮检测不可用：检查 VOXDESK_TURN_PYTHON、VOXDESK_TURN_MODEL 及冻结依赖") from None
        self.runtime = ready

    def _readline(self, timeout):
        try:
            return self.responses.get(timeout=timeout)
        except queue.Empty:
            self.close()
            raise ValueError("动态话轮检测评分进程超时") from None

    def __call__(self, audio):
        import numpy as np
        raw = np.asarray(audio, dtype="<f4").tobytes()
        self.process.stdin.write(json.dumps({"audio": base64.b64encode(raw).decode("ascii")}) + "\n")
        self.process.stdin.flush()
        line = self._readline(10)
        if not line:
            raise RuntimeError("动态话轮检测评分进程已退出")
        result = json.loads(line)
        if "score" not in result:
            raise RuntimeError("动态话轮检测评分失败")
        return result

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


def worker(model):
    # Same preprocessing, versions and CPU settings as the frozen reference.
    for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[key] = "1"
    os.environ.update(USE_TORCH="0", USE_TF="0")
    import importlib.metadata
    import numpy as np
    import onnxruntime as ort
    from transformers import WhisperFeatureExtractor

    versions = {name: importlib.metadata.version(name) for name in ("numpy", "onnxruntime", "transformers")}
    if versions != {"numpy": "2.3.4", "onnxruntime": "1.23.2", "transformers": "4.48.2"}:
        raise ValueError("冻结评分依赖版本不一致")
    if hashlib.sha256(Path(model).read_bytes()).hexdigest() != EXPECTED_MODEL:
        raise ValueError("Smart Turn 模型哈希不一致")
    frontend = WhisperFeatureExtractor(chunk_length=8)
    options = ort.SessionOptions()
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.inter_op_num_threads = options.intra_op_num_threads = 1
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])

    def score(audio):
        t0 = time.perf_counter()
        audio = audio[-128000:]
        if len(audio) < 128000:
            audio = np.pad(audio, (128000 - len(audio), 0), mode="constant", constant_values=0)
        result = frontend(audio, sampling_rate=16000, return_tensors="np", padding="max_length",
                          max_length=128000, truncation=True, do_normalize=True)
        x = np.expand_dims(result.input_features.squeeze(0).astype(np.float32), axis=0)
        t1 = time.perf_counter()
        p = session.run(None, {"input_features": x})[0][0].item()
        if not np.isfinite(x).all() or not np.isfinite(p) or not 0 <= p <= 1:
            raise ValueError("invalid score")
        return dict(score=p, feature_sha256=hashlib.sha256(x.tobytes()).hexdigest(),
                    preprocess_ms=(t1-t0)*1000, inference_ms=(time.perf_counter()-t1)*1000)

    score(np.zeros(16000, np.float32))
    print(json.dumps(dict(ready=True, versions=versions, model_sha256=EXPECTED_MODEL,
                          feature_backend="numpy")), flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        audio = np.frombuffer(base64.b64decode(request["audio"]), dtype="<f4")
        print(json.dumps(score(audio)), flush=True)


if __name__ == "__main__":
    try:
        worker(sys.argv[2])
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}), flush=True)
        raise SystemExit(1)
