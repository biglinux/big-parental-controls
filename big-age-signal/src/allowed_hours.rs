//! Allowed hours from /etc/security/time.conf, read the way pam_time reads them
//! (Linux-PAM 1.7.3, `modules/pam_time/pam_time.c`): every rule naming the
//! user must pass, a field is a left-to-right `&`/`|`/`!` expression, repeated
//! day codes toggle (`MoWk` is Tuesday to Friday), and a range whose start is
//! not before its end runs past midnight. A rule pam_time would reject is
//! ignored, as pam_time does. Only rules whose service and terminal fields are
//! `*` count: the daemon cannot tell which PAM service started a session; a
//! netgroup (`@group`) user field is not resolved either.

use chrono::{DateTime, Datelike, NaiveDate, NaiveDateTime, TimeDelta, TimeZone, Timelike};

/// pam_time reads a field into a buffer of this size and drops one that does
/// not end within it (PAM_TIME_BUFLEN).
const MAX_FIELD_BYTES: usize = 1000;

/// Where a moment falls in a user's allowed hours.
#[derive(Debug, PartialEq)]
pub enum Schedule {
    /// No rule for this user.
    Unrestricted,
    /// Inside the allowed hours; `ends_within` is the number of minutes left
    /// when the hours end within the next five minutes.
    Inside {
        ends_within: Option<u32>,
    },
    Outside,
}

/// Schedule of `username` at `at` under `content`, the bytes of time.conf.
/// Minutes ahead are counted on the clock, so a daylight-saving jump is seen
/// as pam_time will see it.
pub fn schedule_at<Tz: TimeZone>(content: &[u8], username: &str, at: DateTime<Tz>) -> Schedule {
    match allowed(content, username, at.naive_local()) {
        None => Schedule::Unrestricted,
        Some(false) => Schedule::Outside,
        Some(true) => Schedule::Inside {
            ends_within: (1..=5u32).find(|&minutes| {
                at.clone()
                    .checked_add_signed(TimeDelta::minutes(i64::from(minutes)))
                    .is_some_and(|later| {
                        allowed(content, username, later.naive_local()) == Some(false)
                    })
            }),
        },
    }
}

/// Minutes from `at` until `username` must log out, counted on the clock;
/// `None` when no rule applies, outside the allowed hours, or when the hours
/// do not end within a day.
pub fn minutes_until_end<Tz: TimeZone>(
    content: &[u8],
    username: &str,
    at: DateTime<Tz>,
) -> Option<u32> {
    let fields = user_time_fields(content, username);
    let allowed_at = |minutes: u32| {
        let moment = at
            .clone()
            .checked_add_signed(TimeDelta::minutes(i64::from(minutes)))?
            .naive_local();
        let day = 1u8 << moment.weekday().num_days_from_sunday();
        allowed_by(&fields, day, hhmm(moment.hour(), moment.minute()))
    };
    if allowed_at(0)? {
        (1..=24 * 60).find(|&minutes| allowed_at(minutes) == Some(false))
    } else {
        None
    }
}

/// Whether `username` may be logged in at `at`; `None` when no rule applies.
fn allowed(content: &[u8], username: &str, at: NaiveDateTime) -> Option<bool> {
    let today = 1u8 << at.weekday().num_days_from_sunday();
    allowed_by(
        &user_time_fields(content, username),
        today,
        hhmm(at.hour(), at.minute()),
    )
}

/// A clock time as pam_time writes it, HHMM; `hour` is below 24 and `minute`
/// below 60, so the result fits.
fn hhmm(hour: u32, minute: u32) -> u32 {
    hour.strict_mul(100).strict_add(minute)
}

/// Minutes of `day`, counted from midnight, in which `username` may be logged
/// in, as half-open ranges in order; `None` when no rule applies.
pub fn allowed_ranges(content: &[u8], username: &str, day: NaiveDate) -> Option<Vec<(u32, u32)>> {
    let fields = user_time_fields(content, username);
    let today = 1u8 << day.weekday().num_days_from_sunday();
    let mut ranges: Vec<(u32, u32)> = Vec::new();
    for minute in 0..24 * 60 {
        if !allowed_by(&fields, today, hhmm(minute / 60, minute % 60))? {
            continue;
        }
        let next = minute.strict_add(1);
        match ranges.last_mut() {
            Some((_, end)) if *end == minute => *end = next,
            _ => ranges.push((minute, next)),
        }
    }
    Some(ranges)
}

/// The time fields of the rules pam_time checks for `username`.
pub fn user_time_fields(content: &[u8], username: &str) -> Vec<String> {
    let mut fields = Vec::new();
    for [service, terminal, users, times] in rules(content) {
        if service != "*" || terminal != "*" || users.starts_with('@') {
            continue;
        }
        if logic_field(&users, |pattern| Some(user_matches(username, pattern))) == Some(true) {
            fields.push(times);
        }
    }
    fields
}

/// Every well-formed field must allow `now` (HHMM) on the `today` day bit; a
/// malformed one is ignored, as pam_time ignores its rule.
fn allowed_by(fields: &[String], today: u8, now: u32) -> Option<bool> {
    let mut applies = false;
    let mut allowed = true;
    for times in fields {
        let Some(inside) = logic_field(times, |term| time_term(term, today, now)) else {
            continue;
        };
        applies = true;
        allowed &= inside;
    }
    applies.then_some(allowed)
}

/// How a field read by [`Fields`] ended.
#[derive(Clone, Copy, PartialEq)]
enum FieldEnd {
    Separator,
    Newline,
    /// End of input inside a comment, or a field that did not fit.
    Comment,
}

/// pam_time's `read_field`: fields end at `;` or a newline, spaces and tabs
/// collapse, `#` starts a comment that runs to the newline, `\` before a
/// newline joins two lines, and a field that does not end within its window of
/// [`MAX_FIELD_BYTES`] reads as empty, the last line without a newline
/// included. A NUL byte ends the window; pam_time ends its whole buffer
/// there, so with a NUL in a file over one window the two can differ.
struct Fields<'a> {
    bytes: &'a [u8],
    at: usize,
    in_comment: bool,
}

impl Fields<'_> {
    fn next_field(&mut self) -> Option<(String, FieldEnd)> {
        if self.at >= self.bytes.len() {
            return None;
        }
        let start = self.at;
        let mut field = Vec::new();
        let mut on_space = true;
        let window_end = start.saturating_add(MAX_FIELD_BYTES).min(self.bytes.len());
        while let Some(&c) = self.bytes.get(self.at).filter(|_| self.at < window_end) {
            self.at = self.at.strict_add(1);
            if c == 0 {
                self.at = window_end;
                break;
            }
            if self.in_comment && c != b'\n' {
                continue;
            }
            match c {
                b'\n' => {
                    self.in_comment = false;
                    return Some((text(&field), FieldEnd::Newline));
                }
                b';' => return Some((text(&field), FieldEnd::Separator)),
                b'#' => self.in_comment = true,
                b' ' | b'\t' => {
                    if !on_space {
                        on_space = true;
                        field.push(b' ');
                    }
                }
                b'!' => {
                    on_space = true;
                    field.push(b'!');
                }
                b'\\' if self.at < window_end && self.bytes.get(self.at) == Some(&b'\n') => {
                    self.at = self.at.strict_add(1)
                }
                _ => {
                    on_space = false;
                    field.push(c);
                }
            }
        }
        if self.in_comment {
            Some((text(&field), FieldEnd::Comment))
        } else {
            self.in_comment = true;
            Some((String::new(), FieldEnd::Comment))
        }
    }
}

fn text(field: &[u8]) -> String {
    String::from_utf8_lossy(field).trim_matches(' ').to_string()
}

/// Rules as pam_time's `check_account` reads them: an empty first field is
/// skipped, three fields must end at `;`, and a fourth that does too makes
/// the rule poorly terminated; reading then carries on with the next field.
fn rules(content: &[u8]) -> Vec<[String; 4]> {
    let mut fields = Fields {
        bytes: content,
        at: 0,
        in_comment: false,
    };
    let mut rules = Vec::new();
    while let Some((service, end)) = fields.next_field() {
        if service.is_empty() || end != FieldEnd::Separator {
            continue;
        }
        let Some((terminal, FieldEnd::Separator)) = fields.next_field() else {
            continue;
        };
        let Some((users, FieldEnd::Separator)) = fields.next_field() else {
            continue;
        };
        let Some((times, end)) = fields.next_field() else {
            continue;
        };
        if end != FieldEnd::Separator {
            rules.push([service, terminal, users, times]);
        }
    }
    rules
}

fn is_name_byte(c: u8) -> bool {
    c.is_ascii_alphanumeric() || matches!(c, b'*' | b'_' | b'-' | b'.' | b'/' | b':')
}

/// Evaluates a field left to right with no precedence; `None` for garbled syntax
/// or a term `agrees` rejects.
fn logic_field(field: &str, agrees: impl Fn(&str) -> Option<bool>) -> Option<bool> {
    let bytes = field.as_bytes();
    let (mut left, mut and, mut not, mut expect_value) = (false, false, false, true);
    let mut i = 0;
    while let Some(&c) = bytes.get(i) {
        let start = i;
        if is_name_byte(c) {
            while bytes.get(i).copied().is_some_and(is_name_byte) {
                i = i.strict_add(1);
            }
        } else {
            i = i.strict_add(1);
            if !matches!(c, b'&' | b'|' | b'!') {
                continue;
            }
        }
        // A token is ASCII, so its ends are character boundaries.
        let token = field.get(start..i)?;
        if expect_value {
            if token == "!" {
                not = !not;
                continue;
            }
            if !is_name_byte(c) {
                return None;
            }
            let right = agrees(token)? ^ not;
            left = if and { left & right } else { left | right };
            expect_value = false;
        } else {
            match token {
                "&" => and = true,
                "|" => and = false,
                _ => return None,
            }
            expect_value = true;
            not = false;
        }
    }
    if expect_value {
        None
    } else {
        Some(left)
    }
}

/// pam_time's user match: `*` stands for any text, after which the rest of the
/// pattern must end the name.
fn user_matches(user: &str, pattern: &str) -> bool {
    match pattern.split_once('*') {
        None => user == pattern,
        Some((prefix, suffix)) => user.starts_with(prefix) && user.ends_with(suffix),
    }
}

/// One `DAYS HHMM-HHMM` term at weekday bit `today` and time `now` (HHMM).
fn time_term(term: &str, today: u8, now: u32) -> Option<bool> {
    let bytes = term.as_bytes();
    let mut marked = 0u8;
    let mut j = 0usize;
    while let Some(&[first, second]) = bytes.get(j..j.strict_add(2)) {
        if !first.is_ascii_alphabetic() {
            break;
        }
        marked ^= match [first.to_ascii_lowercase(), second.to_ascii_lowercase()] {
            [b's', b'u'] => 0o1,
            [b'm', b'o'] => 0o2,
            [b't', b'u'] => 0o4,
            [b'w', b'e'] => 0o10,
            [b't', b'h'] => 0o20,
            [b'f', b'r'] => 0o40,
            [b's', b'a'] => 0o100,
            [b'w', b'k'] => 0o76,
            [b'w', b'd'] => 0o101,
            [b'a', b'l'] => 0o177,
            _ => return None,
        };
        j = j.strict_add(2);
    }
    if marked == 0 {
        return None;
    }
    let number = |from: usize| {
        let digits = bytes
            .iter()
            .skip(from)
            .take(4)
            .take_while(|b| b.is_ascii_digit())
            .count();
        let value = term
            .get(from..from.strict_add(digits))
            .and_then(|text| text.parse::<u32>().ok())
            .unwrap_or(0);
        (value, digits)
    };
    let (start, start_digits) = number(j);
    j = j.strict_add(start_digits);
    if bytes.get(j) != Some(&b'-') {
        return None;
    }
    let (end, end_digits) = number(j.strict_add(1));
    if end_digits != 4 {
        return None;
    }
    let yesterday_marked = ((marked << 1) | (marked >> 6)) & 0o177;
    Some(if start < end {
        today & marked != 0 && now >= start && now < end
    } else {
        (today & marked != 0 && now >= start) || (today & yesterday_marked != 0 && now <= end)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::Utc;

    /// Day of December 2026, hour, minute.
    type Moment = (u32, u32, u32);

    /// 2026-12-07 is a Monday.
    fn at(day: u32, hour: u32, minute: u32) -> NaiveDateTime {
        NaiveDate::from_ymd_opt(2026, 12, day)
            .and_then(|d| d.and_hms_opt(hour, minute, 0))
            .expect("valid date")
    }

    /// Guards: regression: expected values follow pam_time.c's check_time,
    /// logic_field and is_same, not this module's output.
    #[test]
    fn allowed_matches_pam_time() {
        let cases: &[(&str, Moment, Option<bool>)] = &[
            ("", (7, 12, 0), None),
            ("*;*;ana;Al0800-2000", (7, 12, 0), None),
            ("*;*;kid;Al0800-2000", (7, 7, 59), Some(false)),
            ("*;*;kid;Al0800-2000", (7, 8, 0), Some(true)),
            ("*;*;kid;Al0800-2000", (7, 20, 0), Some(false)),
            ("*;*;kid;al0800-2000", (7, 8, 0), Some(true)),
            ("*;*;kid;Wk0800-2000", (12, 12, 0), Some(false)),
            ("*;*;kid;MoWk0800-2000", (7, 12, 0), Some(false)),
            ("*;*;kid;MoWk0800-2000", (8, 12, 0), Some(true)),
            ("*;*;kid;MoTu0800-2000", (8, 12, 0), Some(true)),
            ("*;*;kid;Al2200-0100", (7, 23, 0), Some(true)),
            ("*;*;kid;Al2200-0100", (8, 1, 0), Some(true)),
            ("*;*;kid;Al2200-0100", (8, 1, 1), Some(false)),
            ("*;*;kid;Al2200-0100", (7, 21, 59), Some(false)),
            ("*;*;kid;Mo2200-0100", (8, 0, 30), Some(true)),
            ("*;*;kid;Mo2200-0100", (7, 0, 30), Some(false)),
            ("*;*;kid;!Al2100-0700", (7, 20, 0), Some(true)),
            ("*;*;kid;!Al2100-0700", (7, 22, 0), Some(false)),
            ("*;*;kid;Al0800-1200|Al1200-1800", (7, 12, 0), Some(true)),
            ("*;*;kid;Al0800-2000&!Sa0000-2400", (12, 9, 0), Some(false)),
            ("*;*;kid|ana;Al0800-2000", (7, 7, 0), Some(false)),
            ("*;*;!ana;Al0800-2000", (7, 7, 0), Some(false)),
            ("*;*;k*;Al0800-2000", (7, 7, 0), Some(false)),
            (
                "*;*;kid;Al0800-2000\n*;*;kid;Al1000-1200",
                (7, 9, 0),
                Some(false),
            ),
            ("*;*;kid;Al0800\n", (7, 7, 0), None),
            ("*;*;kid;Xx0800-2000", (7, 7, 0), None),
            ("*;*;kid;Al0800-2000|", (7, 7, 0), None),
            ("*;*;kid;Al0800-200", (7, 7, 0), None),
            ("login;*;kid;Al0800-2000", (7, 7, 0), None),
            ("*;*;kid;Al0800-2000;x", (7, 7, 0), None),
            ("# *;*;kid;Al0800-2000", (7, 7, 0), None),
            ("*;*;kid;Al0800-\\\n2000 # end", (7, 7, 0), Some(false)),
            ("# note \\\n*;*;kid;Al0800-2000", (7, 7, 0), Some(false)),
            ("*;*;@kid;Al0800-2000", (7, 7, 0), None),
            (";*;*;kid;Al0800-2000", (7, 7, 0), Some(false)),
            ("a;b;c;d;*;*;kid;Al0800-2000", (7, 7, 0), Some(false)),
            ("*;*;kid", (7, 7, 0), None),
            (
                "*;*;kid;Al0800-2000\n*;*;kid;\u{e9}Al0000-2400",
                (7, 7, 0),
                Some(false),
            ),
        ];
        let long_field = format!("*;*;kid;{}Al0800-2000", "!".repeat(1000));
        let long_case = [(long_field.as_str(), (7, 7, 0), None)];
        for &(content, (day, hour, minute), expected) in cases.iter().chain(&long_case) {
            // Each case is a complete file; pam_time drops a last line without a newline.
            assert_eq!(
                allowed(
                    format!("{content}\n").as_bytes(),
                    "kid",
                    at(day, hour, minute)
                ),
                expected,
                "{content:?} at day {day} {hour:02}:{minute:02}"
            );
        }
    }

    /// Guards: regression: each day's ranges agree minute by minute with
    /// `allowed`, which the table above checks against pam_time.
    #[test]
    fn day_ranges_follow_allowed() {
        let rules = [
            "",
            "*;*;kid;Al0800-2030",
            "*;*;kid;Al2200-0600",
            "*;*;kid;!Al1624-1718",
            "*;*;kid;MoTu0800-1200|Fr1300-1400",
            "*;*;kid;Al0800-2000\n*;*;kid;Al1000-1200",
            "*;*;kid;Xx0800-2000",
        ];
        for rule in rules {
            let content = format!("{rule}\n");
            for day in 7..=13 {
                let date = at(day, 0, 0).date();
                let ranges = allowed_ranges(content.as_bytes(), "kid", date);
                for minute in 0..24 * 60 {
                    let expected =
                        allowed(content.as_bytes(), "kid", at(day, minute / 60, minute % 60));
                    let inside = ranges
                        .as_ref()
                        .map(|r| r.iter().any(|&(start, end)| (start..end).contains(&minute)));
                    assert_eq!(inside, expected, "{rule:?} day {day} minute {minute}");
                }
            }
        }
        let wrap = allowed_ranges(b"*;*;kid;Al2200-0600\n", "kid", at(8, 0, 0).date());
        assert_eq!(wrap, Some(vec![(0, 361), (1320, 1440)]));
    }

    /// Guards: regression: the end of the allowed hours across midnight,
    /// hand-computed from the rules.
    #[test]
    fn minutes_until_end_crosses_midnight() {
        let at_23_30 = Utc.with_ymd_and_hms(2026, 12, 7, 23, 30, 0).unwrap();
        let cases: &[(&str, Option<u32>)] = &[
            ("", None),
            ("*;*;kid;Al0800-2000", None),
            ("*;*;kid;Al1800-2400", Some(30)),
            ("*;*;kid;Al2200-0100", Some(91)),
            ("*;*;kid;Mo2200-0100", Some(91)),
            ("*;*;kid;Mo1800-2400|Tu0000-0130", Some(120)),
        ];
        for &(rule, expected) in cases {
            let content = format!("{rule}\n");
            assert_eq!(
                minutes_until_end(content.as_bytes(), "kid", at_23_30),
                expected,
                "{rule:?}"
            );
        }
    }

    #[test]
    fn unterminated_last_line_dropped() {
        assert_eq!(allowed(b"*;*;kid;Al0800-2000", "kid", at(7, 7, 0)), None);
        assert_eq!(
            allowed(b"*;*;kid;Al0800-2000 # note", "kid", at(7, 7, 0)),
            Some(false)
        );
    }

    /// Guards: regression: pam_time ignores these rules or keeps them, as checked
    /// against pam_time itself.
    #[test]
    fn buffer_window_edges() {
        let nul_in_rule = b"*;*;kid;Al0800-2000\0\n";
        assert_eq!(allowed(nul_in_rule, "kid", at(7, 7, 0)), None);
        let nul_in_comment = b"# a\0b\n*;*;kid;Al0800-2000\n";
        assert_eq!(allowed(nul_in_comment, "kid", at(7, 7, 0)), None);
        let mut backslash_at_edge = vec![b'x'; 999];
        backslash_at_edge.extend_from_slice(b"\\\n*;*;kid;Al0800-2000\n");
        assert_eq!(allowed(&backslash_at_edge, "kid", at(7, 7, 0)), Some(false));
    }

    #[test]
    fn warning_minutes_before_the_end() {
        let cases: &[(&str, Moment, Schedule)] = &[
            ("", (7, 12, 0), Schedule::Unrestricted),
            ("*;*;kid;Al0800-2000", (7, 21, 0), Schedule::Outside),
            (
                "*;*;kid;Al0800-2000",
                (7, 19, 54),
                Schedule::Inside { ends_within: None },
            ),
            (
                "*;*;kid;Al0800-2000",
                (7, 19, 55),
                Schedule::Inside {
                    ends_within: Some(5),
                },
            ),
            (
                "*;*;kid;Al0800-2000",
                (7, 19, 59),
                Schedule::Inside {
                    ends_within: Some(1),
                },
            ),
            (
                "*;*;kid;Al0800-1200|Al1200-1800",
                (7, 11, 59),
                Schedule::Inside { ends_within: None },
            ),
            (
                "*;*;kid;Mo1800-2400",
                (7, 23, 55),
                Schedule::Inside {
                    ends_within: Some(5),
                },
            ),
            (
                "*;*;kid;Al0000-2400",
                (7, 23, 59),
                Schedule::Inside { ends_within: None },
            ),
            (
                "*;*;kid;Al2200-0100",
                (7, 23, 59),
                Schedule::Inside { ends_within: None },
            ),
            (
                "*;*;kid;Al2200-0100",
                (8, 0, 56),
                Schedule::Inside {
                    ends_within: Some(5),
                },
            ),
        ];
        for (content, (day, hour, minute), expected) in cases {
            let moment = Utc.from_utc_datetime(&at(*day, *hour, *minute));
            assert_eq!(
                &schedule_at(format!("{content}\n").as_bytes(), "kid", moment),
                expected,
                "{content:?} at day {day} {hour:02}:{minute:02}"
            );
        }
    }
}
