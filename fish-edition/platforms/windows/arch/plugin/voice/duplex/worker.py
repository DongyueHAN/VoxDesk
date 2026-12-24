"""Private stdio worker. No transcripts or PCM persisted here."""
import base64
from collections import deque
import json
from pathlib import Path
import sys
import re
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

import numpy as np

def emit(**fields):
    print(json.dumps(fields, ensure_ascii=False, allow_nan=False), flush=True)

def serve(models):
    t0 = perf_counter()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from inference import engines
    from natural import Natural
    rec, score = engines(models)
    pool = ThreadPoolExecutor(max_workers=1)
    future = ticket = None
    policy = Natural()
    emit(t="ready", initMs=round(1000*(perf_counter()-t0), 2))
    recent = deque(maxlen=16)
    last = current = 0
    for line in sys.stdin:
        if not line.strip():
            continue
        start = perf_counter()
        f = json.loads(line)
        seq, sid = f["seq"], f["senseId"]
        if seq != last+1:
            raise ValueError("frame gap")
        last = seq
        data = base64.b64decode(f["pcm"], validate=True)
        if len(data) != 1024:
            raise ValueError("invalid PCM")
        x = np.frombuffer(data, dtype="<i2").astype(np.float32)/32768
        decision = None
        changes = []
        if not sid:
            recent.append(x)
            current = 0
            voiced = power = 0
            text = ""
        else:
            if f["onset"]:
                current = sid
                voiced = power = 0
                stream = rec.create_stream()
                recent.append(x)
                stream.accept_waveform(16000, np.concatenate(list(recent)[-10:]))
                recent.clear()
                policy.reset()
                continued = False
                ticket = None
            elif current != sid:
                raise ValueError("missing onset")
            else:
                stream.accept_waveform(16000, x)
            while rec.is_ready(stream):
                rec.decode_stream(stream)
            text = rec.get_result(stream).strip()
            if f["voiced"]:
                voiced += 32
                power += f["rms"]**2
            # A previous vote may have lost to resumed native speech.
            if f["p"] >= .5:
                if policy.silence >= 640:
                    continued = True
                ticket = None
            elif ticket is not None and ticket.done():
                policy.confidence, cost = ticket.result()
                policy.cost += cost
                ticket = None
            decision = policy.push(x, f["p"], text)
            # One outstanding immutable audio prefix. Never queue work behind stale scores.
            if (policy.silence >= 192 and policy.voiced >= 128 and
                    policy.confidence is None and (future is None or future.done())):
                def infer(samples):
                    begin = perf_counter()
                    return float(score(samples)), (perf_counter()-begin)*1000
                future = ticket = pool.submit(infer, np.concatenate(policy.audio))
            # Let a modifier or correction attach to an imperative. A confident
            # question or explicit stop can still use the original fast path.
            word = re.sub(r"[\s，。？！,.?!]", "", text)
            hold = 0
            if policy.silence and word:
                if re.search(r"(的|和|在|把|给|从|到|跟|想|要|让|为|或|查|请|再|然后|如果|但是|不过|[昨今明前后]天|上周|下周|本月)$",word):
                    hold = 1920
                elif not continued and len(word)>=5 and re.match(r"^(请|帮|麻烦|查|找|看|列|打开|显示|我想|我需要|我要|把|给|替|能否)",word):
                    # The final-text assembler keeps an additional short
                    # correction window. Avoid stacking both full waits.
                    hold = 1056
            if decision and policy.silence < hold and not re.search(r"(吗|呢|如何|怎么样了?|几点|多少|什么|哪里|哪儿)$",word):
                decision = None
            changes = [e["type"] for e in policy.drain()]
        emit(t="vote", seq=seq, at=f["at"], senseId=sid, partial=text, voicedMs=voiced,
             voiceRms=(power/max(1,voiced//32))**.5, changes=changes,
             action="SUBMIT" if decision and f["quietMs"] else "WAIT",
             decision=decision, computeMs=round(1000*(perf_counter()-start),3))

if __name__ == "__main__":
    serve(Path(sys.argv[1]))
