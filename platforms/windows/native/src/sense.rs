//! A single ordered, bounded SenseVoice decoder, outside the VAD thread.
use super::*;
use std::sync::{
    mpsc::{self, Receiver, SyncSender},
    Arc, Mutex,
};

const SOFT: usize = 500; // 16.0 s; a natural short pause becomes a chunk boundary.
const HARD: usize = 625; // 20.0 s; a memory/compute bound, never an endpoint.
const MAX_TURN: usize = 3750; // 120.0 s of active frames, excluding the pre-roll.
const MAX_SEGMENTS: usize = 9;
const END_QUIET: usize = 18;
const LONG_END_QUIET: usize = 26;
const MAX_CHARS: usize = 2000;
type Epoch = Arc<Mutex<VecDeque<u64>>>;
const EVENT_QUEUE: usize = 24;
fn publish(tx: &SyncSender<Value>, event: Value) {
    // This worker is already isolated from the host. On output overload,
    // fail closed (exit 74) rather than stall VAD or silently lose a final.
    if tx.try_send(event).is_err() {
        std::process::exit(74);
    }
}


struct Piece {
    turn: u64,
    audio: Vec<f32>,
    last: bool,
    unverified_boundary: bool,
}

fn transcribe(rec: &Owned, audio: &[f32]) -> Option<String> {
    let samples = audio.len().try_into().ok()?;
    unsafe {
        let ptr = xz_transcribe(rec.0, audio.as_ptr(), samples);
        if ptr.is_null() {
            return None;
        }
        let result = serde_json::from_slice::<Value>(CStr::from_ptr(ptr).to_bytes());
        SherpaOnnxDestroyOfflineStreamResultJson(ptr);
        Some(result.ok()?["text"].as_str()?.trim().to_owned())
    }
}

fn decode(rec: &Owned, rx: Receiver<Piece>, epoch: &Epoch, out: &SyncSender<Value>) -> Option<()> {
    let mut turn = None;
    let mut text = String::new();
    let mut chars = 0;
    let mut bad = false;
    while let Ok(piece) = rx.recv() {
        if !epoch.lock().ok()?.contains(&piece.turn) {
            continue;
        }
        if turn != Some(piece.turn) {
            turn = Some(piece.turn);
            text.clear();
            chars = 0;
            bad = false;
        }
        if !bad && !piece.audio.is_empty() {
            match transcribe(rec, &piece.audio) {
                Some(value) if !value.is_empty() => {
                    // No overlap or fuzzy prefix deduplication. A genuine
                    // repeated word (or a number/negation) must not be erased.
                    let space = text
                        .chars()
                        .next_back()
                        .is_some_and(|c| c.is_ascii_alphanumeric())
                        && value
                            .chars()
                            .next()
                            .is_some_and(|c| c.is_ascii_alphanumeric());
                    chars += value.chars().count() + usize::from(space);
                    if chars > MAX_CHARS {
                        bad = true;
                    } else {
                        if space {
                            text.push(' ');
                        }
                        text.push_str(&value);
                    }
                }
                // Empty is allowed for a normal short single utterance;
                // for a voiced chunk of a long turn it could be missing text.
                Some(_) if piece.last && text.is_empty() && chars == 0 => {}
                _ => bad = true,
            }
        }
        if piece.last {
            // Later input IDs do not revoke a sealed prior utterance.
            let mut retained = epoch.lock().ok()?;
            if let Some(pos) = retained.iter().position(|id| *id == piece.turn) {
                if bad {
                    publish(out,json!({"t":"final","senseId":piece.turn,"text":"","reason":"segment-failed"}));
                } else {
                    let mut final_event=json!({"t":"final","senseId":piece.turn,"text":text});
                    if piece.unverified_boundary { final_event["reason"]=json!("unverified-boundary"); }
                    publish(out, final_event);
                }
                retained.remove(pos);
            }
        }
    }
    Some(())
}

struct Capture<'a> {
    epoch: &'a Epoch,
    tx: &'a SyncSender<Piece>,
    out: &'a SyncSender<Value>,
    sequence: u64,
    active: bool,
    audio: Vec<f32>,
    pieces: usize,
    age: usize,
    quiet: usize,
    voiced_part: bool,
    recent_pause: Option<usize>,
    last_voiced: usize,
    reason: Option<&'static str>,
    unverified_boundary: bool,
}

impl Capture<'_> {
    fn submit(&mut self, last: bool) -> Option<()> {
        let audio = std::mem::take(&mut self.audio);
        let piece = Piece {
            turn: self.sequence,
            audio: if self.voiced_part { audio } else { Vec::new() },
            last,
            unverified_boundary: self.unverified_boundary,
        };
        if self.pieces >= MAX_SEGMENTS {
            self.reject("too-long")?;
        } else {
            match self.tx.try_send(piece) {
                Ok(()) => self.pieces += 1,
                Err(mpsc::TrySendError::Full(_)) => self.reject("asr-overload")?,
                Err(mpsc::TrySendError::Disconnected(_)) => return None,
            }
        }
        self.voiced_part = false;
        Some(())
    }

    fn reject(&mut self, reason: &'static str) -> Option<()> {
        // Pending pieces are invalidated; any current C API decode is allowed
        // to finish, but it cannot publish or block the VAD thread.
        self.epoch.lock().ok()?.retain(|id| *id != self.sequence);
        self.audio = Vec::new();
        self.reason = Some(reason);
        Some(())
    }

    fn consume(&mut self, frame: &Frame, voiced: bool) -> Option<bool> {
        self.age += 1;
        self.quiet = if voiced { 0 } else { self.quiet + 1 };
        let end = if self.pieces > 0 || self.reason.is_some() {
            LONG_END_QUIET
        } else {
            END_QUIET
        };
        if self.quiet >= end {
            publish(self.out,json!({"t":"endpoint","senseId":self.sequence,"quietMs":self.quiet*32}));
        }
        if self.reason.is_none() {
            self.audio.extend_from_slice(frame);
            self.voiced_part |= voiced;
            if self.quiet >= end {
                self.submit(true)?;
            } else if self.age >= MAX_TURN {
                self.reject("too-long")?;
            } else {
                let n = self.audio.len() / 512;
                if voiced {
                    self.last_voiced = n;
                } else if self.quiet >= 2 && n >= SOFT {
                    self.recent_pause = Some(n);
                }
                if n >= HARD || (n >= SOFT && self.quiet >= 4) {
                    // If the hard window lands on speech, prefer a recent
                    // quiet point. The suffix belongs only to the next piece.
                    let quiet_cut = self.recent_pause.filter(|i| n - i <= 48);
                    if self.quiet < 4 && quiet_cut.is_none() { self.unverified_boundary = true; }
                    let cut = quiet_cut.unwrap_or(n);
                    let suffix = self.audio.split_off(cut * 512);
                    let last_voiced = self.last_voiced.saturating_sub(cut);
                    self.submit(false)?;
                    if self.reason.is_none() {
                        self.audio = suffix;
                        self.last_voiced = last_voiced;
                        self.voiced_part = last_voiced != 0;
                        self.recent_pause = None;
                    }
                }
            }
        }
        if self.quiet >= end {
            if let Some(reason) = self.reason.take() {
                publish(self.out,json!({"t":"final","senseId":self.sequence,"text":"","reason":reason}));
            }
            self.active = false;
            return Some(true);
        }
        Some(false)
    }

    fn start(&mut self, frames: impl Iterator<Item = Frame>, started: Instant) -> Option<()> {
        let mut retained = self.epoch.lock().ok()?;
        self.sequence = self.sequence.checked_add(1)?;
        let saturated = retained.len() >= 2;
        if !saturated {
            retained.push_back(self.sequence);
        }
        publish(self.out,json!({"t":"onset","ms":started.elapsed().as_millis(),"senseId":self.sequence}));
        drop(retained);
        self.active = true;
        self.audio.clear();
        self.pieces = 0;
        self.age = 0;
        self.quiet = 0;
        self.voiced_part = true;
        self.last_voiced = 0;
        self.recent_pause = None;
        self.unverified_boundary = false;
        self.reason = saturated.then_some("asr-overload");
        if !saturated {
            for frame in frames {
                self.audio.extend_from_slice(&frame);
            }
        }
        Some(())
    }
}

pub(super) fn run(tokens: CString, model: CString, vad: Owned) -> Option<()> {
    let epoch = Epoch::default();
    let decoder_epoch = epoch.clone();
    let (out, events) = mpsc::sync_channel(EVENT_QUEUE);
    let decoder_out = out.clone();
    let writer = std::thread::Builder::new().name("sensevoice-events".into()).spawn(move || {
        for event in events {
            if send(event).is_none() { std::process::exit(74); }
        }
    }).ok()?;
    let (tx, rx) = mpsc::sync_channel(2);
    let (ready_tx, ready_rx) = mpsc::sync_channel(0);
    let worker = std::thread::Builder::new()
        .name("sensevoice-decoder".into())
        .spawn(move || {
            // Never move a C handle between Rust threads.
            let rec = Owned::new(
                unsafe { xz_sense(tokens.as_ptr(), model.as_ptr()) },
                SherpaOnnxDestroyOfflineRecognizer,
            )?;
            ready_tx.send(()).ok()?;
            decode(&rec, rx, &decoder_epoch, &decoder_out)
        })
        .ok()?;
    ready_rx.recv().ok()?;
    let mut capture = Capture {
        epoch: &epoch,
        tx: &tx,
        out: &out,
        sequence: 0,
        active: false,
        audio: Vec::new(),
        pieces: 0,
        age: 0,
        quiet: 0,
        voiced_part: false,
        recent_pause: None,
        last_voiced: 0,
        reason: None,
        unverified_boundary: false,
    };
    let started = Instant::now();
    let mut gate = Gate::default();
    let mut recent = VecDeque::new();
    let mut idle = 0u32;
    let outcome = frames(true, |x, rms, playing| {
        idle = if !capture.active && rms < 0.0001 {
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
        if capture.active {
            if capture.consume(&x, p >= 0.45 && rms >= 0.004)? {
                unsafe { xz_reset_vad(vad.0) };
            }
        } else {
            remember(&mut recent, x, 16);
            if gate.push(p, rms, playing) {
                let skip = recent.len().saturating_sub(if playing { 10 } else { 16 });
                capture.start(recent.drain(..).skip(skip), started)?;
                gate = Gate::default();
            }
        }
        Some(true)
    });
    if outcome.is_none() {
        epoch.lock().ok()?.clear();
    } else if capture.active {
        epoch.lock().ok()?.retain(|id| *id != capture.sequence);
    }
    drop(tx);
    if !matches!(worker.join(), Ok(Some(()))) || outcome.is_none() {
        // Never compete with the writer from ears::main's error path.
        std::process::exit(74);
    }
    drop(out);
    writer.join().ok()?;
    outcome
}
