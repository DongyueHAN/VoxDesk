// 16 kHz mono input. One role per process, with no microphone or file recording.
mod review;
mod sense;
use base64::{engine::general_purpose::STANDARD, Engine};
use review::Review;
use serde_json::{json, Value};
use std::{
    collections::VecDeque,
    ffi::{c_char, c_void, CStr, CString},
    io::{self, BufRead, Read, Write},
    os::windows::ffi::OsStrExt,
    path::Path,
    time::Instant,
};

type Ptr = *const c_void;
type Frame = [f32; 512];
extern "C" {
    fn xz_sense(tokens: *const c_char, model: *const c_char) -> Ptr;
    fn xz_transcribe(rec: Ptr, samples: *const f32, n: i32) -> *const c_char;
    fn SherpaOnnxDestroyOfflineRecognizer(p: Ptr);
    fn SherpaOnnxDestroyOfflineStreamResultJson(s: *const c_char);
    fn xz_rec(files: *const *const c_char) -> Ptr;
    fn xz_spot(files: *const *const c_char) -> Ptr;
    fn xz_hit(k: Ptr, s: Ptr, bounds: *mut f32) -> i32;
    fn xz_vad(file: *const u16) -> Ptr;
    fn xz_reset_vad(v: Ptr);
    fn xz_probability(v: Ptr, frame: *const f32) -> f32;
    fn xz_free_vad(v: Ptr);
    fn SherpaOnnxDestroyOnlineRecognizer(p: Ptr);
    fn SherpaOnnxDestroyKeywordSpotter(p: Ptr);
    fn SherpaOnnxCreateOnlineStream(p: Ptr) -> Ptr;
    fn SherpaOnnxCreateKeywordStream(p: Ptr) -> Ptr;
    fn SherpaOnnxDestroyOnlineStream(s: Ptr);
    fn SherpaOnnxOnlineStreamAcceptWaveform(s: Ptr, rate: i32, x: *const f32, n: i32);
    fn SherpaOnnxOnlineStreamInputFinished(s: Ptr);
    fn SherpaOnnxIsOnlineStreamReady(p: Ptr, s: Ptr) -> i32;
    fn SherpaOnnxIsKeywordStreamReady(p: Ptr, s: Ptr) -> i32;
    fn SherpaOnnxDecodeOnlineStream(p: Ptr, s: Ptr);
    fn SherpaOnnxDecodeKeywordStream(p: Ptr, s: Ptr);
    fn SherpaOnnxGetOnlineStreamResultAsJson(p: Ptr, s: Ptr) -> *const c_char;
    fn SherpaOnnxDestroyOnlineStreamResultJson(s: *const c_char);
}
// All objects stay on this thread and streams are dropped before their engine.
struct Owned(Ptr, unsafe extern "C" fn(Ptr));
impl Drop for Owned {
    fn drop(&mut self) {
        unsafe { (self.1)(self.0) }
    }
}
impl Owned {
    fn new(p: Ptr, free: unsafe extern "C" fn(Ptr)) -> Option<Self> {
        if p.is_null() {
            None
        } else {
            Some(Self(p, free))
        }
    }
}
struct Stream(Owned);
impl Stream {
    fn new(p: Ptr) -> Option<Self> {
        Some(Self(Owned::new(p, SherpaOnnxDestroyOnlineStream)?))
    }
    fn ptr(&self) -> Ptr {
        self.0 .0
    }
    fn feed(&self, x: &[f32]) {
        unsafe {
            SherpaOnnxOnlineStreamAcceptWaveform(self.ptr(), 16000, x.as_ptr(), x.len() as i32)
        }
    }
    fn decode(&self, rec: &Owned) {
        unsafe {
            while SherpaOnnxIsOnlineStreamReady(rec.0, self.ptr()) == 1 {
                SherpaOnnxDecodeOnlineStream(rec.0, self.ptr())
            }
        }
    }
    fn finish(self, rec: &Owned) -> Option<String> {
        self.feed(&[0.; 6400]);
        self.decode(rec);
        unsafe { SherpaOnnxOnlineStreamInputFinished(self.ptr()) };
        self.decode(rec);
        unsafe {
            let s = SherpaOnnxGetOnlineStreamResultAsJson(rec.0, self.ptr());
            if s.is_null() {
                return None;
            }
            let result = serde_json::from_slice::<Value>(CStr::from_ptr(s).to_bytes());
            SherpaOnnxDestroyOnlineStreamResultJson(s);
            Some(
                result.ok()?["text"]
                    .as_str()?
                    .trim()
                    .chars()
                    .take(2000)
                    .collect(),
            )
        }
    }
}
fn send(m: Value) -> Option<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{m}").ok()?;
    out.flush().ok()
}
fn packet(m: &Value, asr: bool) -> Option<Vec<u8>> {
    let data = STANDARD.decode(m["pcm"].as_str()?).ok()?;
    let limit = if asr && m["t"] == "replay" { 250 } else { 1 };
    (!data.is_empty() && data.len() <= limit * 1024 && data.len() % 1024 == 0).then_some(data)
}
fn frames(asr: bool, mut consume: impl FnMut(Frame, f32, bool) -> Option<bool>) -> Option<()> {
    packets(asr, |frame, rms, packet, _| consume(frame, rms, packet["playing"] == true))
}
fn packets(asr: bool, mut consume: impl FnMut(Frame, f32, &Value, &[u8]) -> Option<bool>) -> Option<()> {
    let mut input = io::stdin().lock();
    let mut buf = Vec::new();
    let limit = if asr { 350000 } else { 1500 };
    send(json!({"t":"ready"}))?;
    loop {
        buf.clear();
        let n = input
            .by_ref()
            .take(limit + 1)
            .read_until(b'\n', &mut buf)
            .ok()?;
        if n == 0 {
            return Some(());
        }
        if n > limit as usize {
            if buf.last() != Some(&b'\n') {
                input.skip_until(b'\n').ok()?;
            }
            continue;
        }
        let Ok(m) = serde_json::from_slice::<Value>(&buf) else {
            continue;
        };
        let Some(data) = packet(&m, asr) else {
            continue;
        };
        for bytes in data.as_chunks::<1024>().0 {
            let frame: Frame = std::array::from_fn(|i| {
                i16::from_le_bytes([bytes[2 * i], bytes[2 * i + 1]]) as f32 / 32768.
            });
            let rms = (frame.iter().map(|x| x * x).sum::<f32>() / 512.).sqrt();
            if !consume(frame, rms, &m, bytes)? {
                // Stay latched until the host closes this worker.
                io::copy(&mut input, &mut io::sink()).ok()?;
                return Some(());
            }
        }
    }
}
#[derive(Default)]
struct Gate {
    consecutive: u8,
    window: u8,
}
impl Gate {
    fn push(&mut self, p: f32, rms: f32, playing: bool) -> bool {
        let voiced = p >= 0.62 && rms >= if playing { 0.009 } else { 0.004 };
        self.consecutive = if voiced {
            self.consecutive.saturating_add(1)
        } else {
            0
        };
        self.window = if playing {
            ((self.window << 1) | voiced as u8) & 31
        } else {
            0
        };
        if playing {
            voiced && self.window.count_ones() >= 4
        } else {
            self.consecutive >= 3
        }
    }
}
fn remember(q: &mut VecDeque<Frame>, x: Frame, n: usize) {
    if q.len() == n {
        q.pop_front();
    }
    q.push_back(x)
}
fn asr(rec: Owned, vad: Owned) -> Option<()> {
    let pre = 8;
    let mut gate = Gate::default();
    let mut recent = VecDeque::new();
    let mut stream: Option<(Stream, Review)> = None;
    let (mut quiet, mut age) = (0, 0);
    let mut idle = 0u32;
    let start = Instant::now();
    frames(true, |x, rms, playing| {
        // Bound recurrent drift during prolonged digital silence. Do not skip
        // quiet frames within speech, including the endpoint decision window.
        idle = if stream.is_none() && rms < 0.0001 {
            idle.saturating_add(1)
        } else {
            0
        };
        let p = if idle > 16 {
            0.
        } else {
            unsafe { xz_probability(vad.0, x.as_ptr()) }
        };
        if !(0.0..=1.0).contains(&p) {
            return None;
        }
        if let Some((s, review)) = stream.as_mut() {
            review.push(&x);
            s.feed(&x);
            s.decode(&rec);
            age += 1;
            quiet = if p >= 0.45 && rms >= 0.004 {
                0
            } else {
                quiet + 1
            };
            if quiet >= 18 || age >= 900 {
                unsafe { xz_reset_vad(vad.0) };
                let (s, review) = stream.take()?;
                let first = s.finish(&rec)?;
                let text = review.resolve(first, |audio| {
                    let alt = Stream::new(unsafe { SherpaOnnxCreateOnlineStream(rec.0) })?;
                    alt.feed(audio);
                    alt.decode(&rec);
                    alt.finish(&rec)
                });
                send(json!({"t":"final","text":text}))?;
            }
        } else {
            remember(&mut recent, x, pre.max(10));
            if gate.push(p, rms, playing) {
                send(json!({"t":"onset","ms":start.elapsed().as_millis()}))?;
                let s = Stream::new(unsafe { SherpaOnnxCreateOnlineStream(rec.0) })?;
                let mut review = Review::default();
                // Keep the stricter echo window while the assistant is speaking.
                let skip = recent.len().saturating_sub(if playing { 10 } else { pre });
                for f in recent.drain(..).skip(skip) {
                    review.push(&f);
                    s.feed(&f);
                    s.decode(&rec);
                }
                stream = Some((s, review));
                gate = Gate::default();
                quiet = 0;
                age = 0;
            }
        }
        Some(true)
    })
}
fn wake(k: Owned) -> Option<()> {
    let mut recent = VecDeque::new();
    let (mut seq, mut first) = (0u64, 0u64);
    let (mut quiet, mut onset, mut length) = (0u64, 0, 0);
    let mut blocked = false;
    let mut stream: Option<Stream> = None;
    frames(false, |x, rms, _| {
        seq += 1;
        let loud = rms >= 0.006;
        quiet = if loud { 0 } else { quiet + 1 };
        if blocked {
            blocked = quiet < 18;
            return Some(true);
        }
        if let Some(s) = stream.as_ref() {
            s.feed(&x);
            length += 1
        } else {
            remember(&mut recent, x, 8);
            onset = if loud { onset + 1 } else { 0 };
            if onset < 2 {
                return Some(true);
            }
            let s = Stream::new(unsafe { SherpaOnnxCreateKeywordStream(k.0) })?;
            first = seq - recent.len() as u64 + 1;
            for f in recent.drain(..) {
                s.feed(&f)
            }
            stream = Some(s);
            length = 0;
        }
        let s = stream.as_ref()?.ptr();
        unsafe {
            while SherpaOnnxIsKeywordStreamReady(k.0, s) == 1 {
                SherpaOnnxDecodeKeywordStream(k.0, s);
                let mut bounds = [-1.; 2];
                match xz_hit(k.0, s, bounds.as_mut_ptr()) {
                    0 => continue,
                    1 => {
                        if (0.0..=0.7).contains(&bounds[0])
                            && (0.0..=1.65).contains(&(bounds[1] - bounds[0]))
                        {
                            send(json!({"t":"wake","from":first}))?;
                            return Some(false);
                        }
                        blocked = true;
                        break;
                    }
                    _ => return None,
                }
            }
        }
        if blocked || quiet >= 18 || length >= 84 {
            blocked = quiet < 18;
            stream = None;
            onset = 0;
        }
        Some(true)
    })
}
fn open_vad(file: &str) -> Option<Owned> {
    // Resolve relative paths in the specified worker directory, without a
    // lossy round trip through the system code page or a MAX_PATH buffer.
    let path = Path::new(file).canonicalize().ok()?;
    if !path.is_file() {
        return None;
    }
    let wide: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    Owned::new(unsafe { xz_vad(wide.as_ptr()) }, xz_free_vad)
}

fn run(args: &[String]) -> Option<()> {
    let files = [
        "tokens.txt",
        "encoder.int8.onnx",
        "decoder.int8.onnx",
        "joiner.int8.onnx",
        "keywords.txt",
    ];
    let dir = Path::new(args.get(1)?);
    let paths = files.map(|name| dir.join(name));
    if args[0] == "sense" && args.len() == 3 {
        let model = dir.join("model.int8.onnx");
        if !model.is_file() || !paths[0].is_file() {
            return None;
        }
        let tokens = CString::new(paths[0].to_str()?).ok()?;
        let model = CString::new(model.to_str()?).ok()?;
        let vad = open_vad(&args[2])?;
        return sense::run(tokens, model, vad);
    }
    let count = if args[0] == "wake" { 5 } else { 3 };
    if paths[..count].iter().any(|p| !p.is_file()) {
        return None;
    }
    let names = paths.map(|p| CString::new(p.to_string_lossy().as_bytes()).unwrap());
    let raw = names.each_ref().map(|s| s.as_ptr());
    match args[0].as_str() {
        "wake" if args.len() == 2 => wake(Owned::new(
            unsafe { xz_spot(raw.as_ptr()) },
            SherpaOnnxDestroyKeywordSpotter,
        )?),
        "asr" if args.len() == 3 => {
            let vad = open_vad(&args[2])?;
            let rec = Owned::new(
                unsafe { xz_rec(raw.as_ptr()) },
                SherpaOnnxDestroyOnlineRecognizer,
            )?;
            asr(rec, vad)
        }
        _ => None,
    }
}
fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if run(&args).is_none() {
        let code = if args.first().is_some_and(|s| s == "wake") {
            "wake-engine"
        } else {
            "asr-engine"
        };
        let _ = send(json!({"t":"error","code":code}));
        std::process::exit(1)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn playback_gate() {
        let mut g = Gate::default();
        for _ in 0..10 {
            assert!(!g.push(0.9, 0.008, true))
        }
        for p in [0.7, 0.7, 0.3, 0.7] {
            assert!(!g.push(p, 0.012, true))
        }
        assert!(g.push(0.7, 0.012, true));
        let mut g = Gate::default();
        for i in 1..=3 {
            assert_eq!(g.push(0.62, 0.004, false), i == 3)
        }
    }
    #[test]
    fn replay_limits() {
        for n in [0, 1, 1024, 2048, 256000, 257024] {
            let m = json!({"t":"replay","pcm":STANDARD.encode(vec![0;n])});
            assert_eq!(
                packet(&m, true).is_some(),
                matches!(n, 1024 | 2048 | 256000)
            );
            assert_eq!(packet(&m, false).is_some(), n == 1024);
        }
    }
}
