"""Causal Chinese endpoint for desktop use. All times are PCM offsets in ms."""
from collections import deque
from time import perf_counter
import re
import numpy as np

OPEN = re.compile(r"(想知道|想问(?:一下)?|我想|请问|帮我|能不能|看一下|看看|今天的|如果|但是|然后|不过|以及|还有|只看|只说|那个|改成|改为|不对|不是|等会儿我|我的|因为|我要|我说的是|请帮我|顺便|的话|帮我查|我需要|其实|比如)$|(?:新增|添加|新建|记下|修改|增加)(?:一[个条项])?(?:待|代|带|待办|代办|带办|待办事项)?$")
CLOSED = re.compile(r"(怎么样了?|如何|进度|结果|了吗|吗|呢|失败[项下]|待办清单|几点了|可以了|谢谢|你好|说完了)$")
STOP = re.compile(r"^(停|等一|先停|暂停|别说了|停止播报|等一下|停一下|停止)$")


class Natural:
    def __init__(self, score=None):
        self.score = score
        self.reset()

    def reset(self):
        self.audio = deque(maxlen=250)
        self.events = []
        self.silence = self.stable = self.cost = self.voiced = 0
        self.last = self.draft = ""
        self.confidence = None
        self.was_open = self.late_revision = False

    def drain(self):
        changes, self.events = self.events, []
        return changes

    def push(self, frame, probability, text):
        self.audio.append(frame.copy())
        talking = probability >= .5
        self.voiced += int(talking)*32
        self.silence = 0 if talking else self.silence + 32
        changed = text != self.last
        if self.draft and (talking or changed):
            self.events.append(dict(type="resumed", reason="voice" if talking else "revision"))
            self.draft = ""
        self.stable = 0 if changed else self.stable + 32
        self.last = text
        if talking:
            self.late_revision = False
            self.confidence = None
            return
        word = re.sub(r"[\s，,。！？!?、…]+", "", text)
        delay = self.silence

        def end(reason):
            return dict(strategy="natural", reason=reason, silence=delay, stable=self.stable,
                        score=self.confidence, compute=round(self.cost, 1), held=self.was_open)

        if changed and delay>=544:
            self.late_revision = True
        if not word:
            return end("no_partial") if delay >= 960 else None
        if OPEN.search(word):
            self.was_open = True
            return end("incomplete_timeout") if delay >= 1920 else None
        if STOP.fullmatch(word) and delay>=192 and self.stable>=96:
            return end("explicit_stop")
        if delay >= 224 and self.stable >= 96 and not self.draft:
            self.draft = text
            self.events.append(dict(type="eager", text=text, silence=delay))
        # A clipped final noun often arrives one ASR chunk before its last syllable.
        # Let the user attach a modifier. A resumed voice always wins on that frame.
        if re.search(r"(项目进|只看|失败的部|检查日|需要补)$", word) and delay < 1792:
            self.was_open = True
            return
        if self.late_revision and re.search(r"(帮我|请|麻烦).{4,}(进度|报告|结果|清单|情况|任务)$",word) and delay<1728:
            self.was_open = True
            return
        if self.score and delay>=384 and self.confidence is None and self.voiced>=128:
            start = perf_counter()
            self.confidence = round(float(self.score(np.concatenate(self.audio))),4)
            self.cost += (perf_counter()-start)*1000
        # One late score, independent of the frozen three-point policy.
        if self.stable >= 160:
            if CLOSED.search(word) and delay>=480 and (self.confidence or 0)>=.68:
                return end("stable_closed")
            if delay>=608 and (self.confidence or 0)>=.82:
                return end("confident")
            if delay>=640 and CLOSED.search(word):
                return end("closed_timeout")
            if delay>=864:
                return end("stable_timeout")
        if delay>=1152:
            return end("unstable_timeout")
