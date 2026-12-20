use regex::Regex;
use std::sync::LazyLock;
const DIGITS: [char; 10] = ['零', '一', '二', '三', '四', '五', '六', '七', '八', '九'];
fn digits(s: &str) -> String {
    s.bytes().map(|b| DIGITS[(b - b'0') as usize]).collect()
}
fn integer(s: &str) -> String {
    if s.len() > 16 {
        return digits(s);
    }
    let s = s.trim_start_matches('0');
    if s.is_empty() {
        return "零".into();
    }
    let mut out = String::new();
    let mut gap = false;
    for base in (0..s.len().div_ceil(4)).rev() {
        let end = s.len() - base * 4;
        let g = &s[end.saturating_sub(4)..end];
        if g.trim_matches('0').is_empty() {
            gap = true;
            continue;
        }
        if !out.is_empty() && (gap || g.starts_with('0')) {
            out.push('零')
        }
        gap = false;
        let g = g.trim_start_matches('0');
        for (i, b) in g.bytes().enumerate() {
            if b == b'0' {
                gap = true;
                continue;
            }
            if gap {
                out.push('零');
                gap = false;
            }
            let place = g.len() - 1 - i;
            if !(out.is_empty() && place == 1 && b == b'1') {
                out.push(DIGITS[(b - b'0') as usize]);
            }
            out.push_str(["", "十", "百", "千"][place]);
        }
        out.push_str(["", "万", "亿", "万亿"][base]);
        gap = false;
    }
    out
}
static NUM: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"[0-9]{4}[-/.][0-9]{1,2}[-/.][0-9]{1,2}|(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?|(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?%?").unwrap()
});
static CODE: LazyLock<Regex> = LazyLock::new(|| {
    Regex::new(r"(验证码|编号|单号|密码|尾号|电话|手机|邮编|学号|工号|账号|房间号)[为是]?[ ：:]*$")
        .unwrap()
});
pub fn speak(raw: &str) -> String {
    let s: String = raw
        .chars()
        .map(|c| match c {
            '０'..='９' | '．' | '％' | '－' | '＋' => {
                char::from_u32(c as u32 - 0xfee0).unwrap()
            }
            _ => c,
        })
        .collect();
    let mut t = String::new();
    for (i, c) in s.char_indices() {
        let next = &s[i + c.len_utf8()..];
        let prev = i > 0 && s.as_bytes()[i - 1].is_ascii_digit();
        let num = next.starts_with(|x: char| x.is_ascii_digit());
        if prev && num && c == '：' {
            t.push(':')
        } else if c == '-' && !prev && num {
            t.push('负')
        } else if prev
            && num
            && matches!(c, '-' | '~' | '～')
            && next
                .trim_start_matches(|x: char| x.is_ascii_digit())
                .starts_with(['个', '次', '天', '岁', '元', '米', '%', '点'])
        {
            t.push('到')
        } else {
            t.push(c)
        }
    }
    NUM.replace_all(&t, |caps: &regex::Captures| {
        let m = caps.get(0).unwrap();
        let tok = m.as_str();
        if tok.contains(':') {
            let a: Vec<_> = tok.split(':').collect();
            let mut r = integer(a[0]) + "点";
            if a[1] != "00" || a.len() > 2 {
                r += &if a[1] == "00" {
                    "零".to_string()
                } else if a[1].starts_with('0') {
                    digits(a[1])
                } else {
                    integer(a[1])
                };
                r += "分";
            }
            if a.len() > 2 {
                r += &integer(a[2]);
                r += "秒";
            }
            return r;
        }
        let date: Vec<_> = tok.split(['-', '/', '.']).collect();
        if date.len() == 3 {
            return digits(date[0]) + "年" + &integer(date[1]) + "月" + &integer(date[2]) + "日";
        }
        let clean = tok.trim_end_matches('%').replace(',', "");
        let (w, frac) = clean.split_once('.').unwrap_or((&clean, ""));
        let right = &t[m.end()..];
        if frac.is_empty() && !tok.ends_with('%') {
            if CODE.is_match(&t[..m.start()]) {
                return digits(w);
            }
            if w.len() <= 2 && right.starts_with(['月', '日', '点', '时']) {
                return integer(w);
            }
            if w.len() == 4 && right.starts_with('年')
                || w.len() > 1 && w.starts_with('0')
                || w.len() == 11 && w.starts_with('1')
            {
                return digits(w);
            }
        }
        let mut r = if tok.ends_with('%') { "百分之" } else { "" }.to_string() + &integer(w);
        if !frac.is_empty() {
            r.push('点');
            r += &digits(frac)
        }
        r
    })
    .into_owned()
}

#[test]
fn shared_cases() {
    let cases: std::collections::BTreeMap<String, String> =
        serde_json::from_str(include_str!("../numbers.json")).unwrap();
    for (s, expected) in cases {
        assert_eq!(speak(&s), expected);
        assert_eq!(speak(&expected), expected);
    }
}
