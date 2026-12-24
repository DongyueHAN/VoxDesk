// Re-decode only short utterances. Keep the first result unless both alternate
// acoustic views agree on one insertion/deletion. No dictionary substitutions.
const LIMIT: usize = 16000 * 6;

#[derive(Default)]
pub struct Review {
    audio: Vec<f32>,
    overflow: bool,
}
impl Review {
    pub fn push(&mut self, frame: &[f32]) {
        if self.overflow {
            return;
        }
        if self.audio.len() + frame.len() > LIMIT {
            self.overflow = true;
            self.audio = Vec::new();
            return;
        }
        self.audio.extend_from_slice(frame);
    }
    pub fn resolve(
        self,
        first: String,
        mut decode: impl FnMut(&[f32]) -> Option<String>,
    ) -> String {
        if self.overflow || self.audio.is_empty() || first.chars().count() < 4 {
            return first;
        }
        let Some(fast) = decode(&resample(&self.audio, 12, 0)) else {
            return first;
        };
        let numeric = numeric_tail(&first, &fast);
        if !numeric && !single_edit(&first, &fast) {
            return first;
        }
        // Offset the slower view by 100 ms to vary the decoder chunk boundaries.
        if decode(&resample(&self.audio, 8, 1600)).as_ref() != Some(&fast) {
            return first;
        }
        // A numeric suffix also needs a third check at a milder rate.
        if !numeric || decode(&resample(&self.audio, 9, 1600)).as_ref() == Some(&fast) {
            fast
        } else {
            first
        }
    }
}
// Input advances by step/10 samples per output sample.
fn resample(audio: &[f32], step: usize, prefix: usize) -> Vec<f32> {
    let mut out = vec![0.; prefix];
    out.reserve((audio.len() * 10).div_ceil(step));
    for j in (0..audio.len() * 10).step_by(step) {
        let i = j / 10;
        let a = audio[i];
        let b = audio.get(i + 1).copied().unwrap_or(a);
        out.push(((a as f64 * (10 - j % 10) as f64 + b as f64 * (j % 10) as f64) / 10.) as f32);
    }
    out
}
// Do not rewrite an existing number. Only consider a single final digit
// or unit after a number, backed by all three alternate decoding passes.
fn numeric_tail(first: &str, second: &str) -> bool {
    let Some(suffix) = second.strip_prefix(first) else {
        return false;
    };
    let digit = |c: char| "零一二三四五六七八九十百千万亿两幺".contains(c);
    let mut end = first.chars().rev();
    let Some(last) = end.next() else { return false };
    if !digit(last) {
        return false;
    }
    let mut chars = suffix.chars();
    let Some(c) = chars.next() else { return false };
    chars.next().is_none()
        && ("点分秒时年月日号元".contains(c)
            || (digit(c)
                && c != last
                && end
                    .next()
                    .is_some_and(|p| digit(p) || (p == '点' && c == '十'))))
}
fn single_edit(first: &str, second: &str) -> bool {
    if first == second {
        return false;
    }
    let a: Vec<_> = first.chars().collect();
    let b: Vec<_> = second.chars().collect();
    let (long, short) = if a.len() > b.len() {
        (&a, &b)
    } else {
        (&b, &a)
    };
    if long.len() != short.len() + 1 {
        return false;
    }
    let i = long.iter().zip(short).take_while(|(x, y)| x == y).count();
    // Protect the first syllable and never shorten the end of a phrase.
    if i == 0 || (a.len() > b.len() && i == short.len()) || long[i + 1..] != short[i..] {
        return false;
    }
    let ch = long[i];
    // Never insert/drop digits, numeric units, negatives or repeated syllables.
    ('\u{4e00}'..='\u{9fff}').contains(&ch)
        && !"零〇一二三四五六七八九十百千万亿两幺点分秒时半年月日号元块第不没无勿非别未否莫禁免停"
            .contains(ch)
        && long[i - 1] != ch
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cautious_review() {
        assert!(single_edit("请问到了没呀", "请问到了没呀啊"));
        assert!(!single_edit("我们去去过那里", "我们去过那里"));
        assert!(single_edit("我们去个公园", "我们去公园"));
        for (a, b) in [
            ("请不要发出去", "请要发出去"),
            ("尾号是七八", "尾号是七"),
            ("明天开会", "后天开会"),
            ("今天早上好", "天早上好"),
            ("再说一遍吧", "再说一遍"),
            ("订单号是102", "订单号是12"),
            ("听听音乐吧", "听音乐吧"),
        ] {
            assert!(!single_edit(a, b))
        }
    }
    #[test]
    fn numeric_tail_needs_three_confirmations() {
        assert!(!numeric_tail("现在三点十分", "现在三点十分一"));
        assert!(!numeric_tail("验证码一二三", "验证码一二四"));
        assert!(!numeric_tail("验证码一二三", "验证码一二"));
        assert!(!numeric_tail("验证码一二三", "验证码一二三三"));
        for (last, expected) in [
            ("验证码三二一", "验证码三二一"),
            ("验证码三二一九", "验证码三二一九"),
        ] {
            let mut r = Review::default();
            r.push(&[0.; 512]);
            let mut guesses = ["验证码三二一九", "验证码三二一九", last].into_iter();
            assert_eq!(
                r.resolve("验证码三二一".into(), |_| guesses
                    .next()
                    .map(String::from)),
                expected
            );
        }
    }
    #[test]
    fn disagreement_and_overflow_keep_original() {
        let mut r = Review::default();
        r.push(&[0.; 512]);
        let mut guesses = ["今天天气好啊", "今天天气好呀"].into_iter();
        assert_eq!(
            r.resolve("今天天气好".into(), |_| guesses
                .next()
                .map(String::from)),
            "今天天气好"
        );
        let mut r = Review::default();
        r.push(&vec![0.; LIMIT + 1]);
        r.push(&[0.; 512]);
        assert_eq!(r.resolve("今天天气好".into(), |_| panic!()), "今天天气好");
    }
}
