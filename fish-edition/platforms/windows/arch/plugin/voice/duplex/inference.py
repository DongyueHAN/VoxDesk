"""Local CPU inference. No network access or external project imports."""
import hashlib
import numpy as np

PINS = {
    "encoder.int8.onnx": "81a70226a8934e6ed92aa1d4fc486b428b5398e2f2619ed4897b7294cab90e9a",
    "decoder.int8.onnx": "f3cca9f77bb9d93c8fcbfb63ae617b6b1ee96818df3aa3b151c40658fe38594f",
    "tokens.txt": "59aba8873a2ed1e122c25fee421e25f283b63290efbde85c1f01a853d83cb6e6",
    "smart-turn-v3.2-cpu.onnx": "2bb026316b14a660486a75b1733cd3fbab8c2fd0314dc9af7be49f8cca967e4f",
}


def mel_bank():
    # 80 area-normalized triangular filters on the Slaney scale, 16 kHz.
    step = np.log(6.4) / 27
    mel = np.linspace(0, 15 + np.log(8) / step, 82)
    hz = np.where(mel < 15, mel * (200 / 3), 1000 * np.exp(step * (mel - 15)))
    freq = np.arange(201)[:, None] * 40
    slopes = (freq - hz[:-1]) / np.diff(hz)
    triangles = np.maximum(0, np.minimum(slopes[:, :-1], 1 - slopes[:, 1:]))
    return triangles * (2 / (hz[2:] - hz[:-2]))


def engines(root):
    for name, digest in PINS.items():
        with (root / name).open("rb") as model:
            if hashlib.file_digest(model, "sha256").hexdigest() != digest:
                raise ValueError("model checksum mismatch: " + name)
    import sherpa_onnx
    import onnxruntime as ort

    rec = sherpa_onnx.OnlineRecognizer.from_paraformer(
        tokens=str(root / "tokens.txt"), encoder=str(root / "encoder.int8.onnx"),
        decoder=str(root / "decoder.int8.onnx"), num_threads=1,
        sample_rate=16000, feature_dim=80, decoding_method="greedy_search",
        enable_endpoint_detection=False)
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = opts.inter_op_num_threads = 1
    model = ort.InferenceSession(str(root / "smart-turn-v3.2-cpu.onnx"), opts,
                                 providers=["CPUExecutionProvider"])
    mel = mel_bank()
    window = np.hanning(401)[:-1]

    def score(samples):
        x = np.pad(samples[-128000:], (max(0, 128000-len(samples)), 0))
        x = (x-x.mean()) / np.sqrt(x.var()+1e-7)
        frames = np.lib.stride_tricks.sliding_window_view(np.pad(x, 200, mode="reflect"), 400)[::160][:-1]
        stft = np.fft.rfft(frames * window).astype(np.complex64)
        values = np.log10(np.maximum(1e-10, (np.abs(stft, dtype=np.float64)**2) @ mel))
        features = ((np.maximum(values, values.max()-8)+4)/4).T[None].astype(np.float32)
        result = float(model.run(None, {"input_features": features})[0].item())
        if not 0 <= result <= 1:
            raise ValueError("invalid score")
        return result

    return rec, score
