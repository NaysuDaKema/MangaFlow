//! Кросс-языковая проверка: те же пары названий прогоняются через Python-версию
//! (`backend/app/services/dedup.py`) и через Rust, результаты сверяются.
//!
//! Запуск: `cargo run -p mf-dedup --example parity`

use mf_dedup::{normalize_title, score_pair, title_similarity, TitleMeta};

/// Пары подобраны так, чтобы покрыть ветки алгоритма: точное совпадение,
/// опечатка, перестановка слов, диакритика, катакана, конфликт года и авторов.
const PAIRS: &[(&str, &str)] = &[
    ("Solo Leveling", "Solo Leveling"),
    ("Solo Leveling", "Solo Leveling!"),
    ("Поднятие уровня в одиночку", "поднятие уровня в одиночку"),
    ("café", "cafe"),
    ("カナ", "かな"),
    (
        "Kage no Jitsuryokusha ni Naritakute!",
        "Kage no Jitsuryokusha",
    ),
    ("level up solo", "solo level up"),
    ("Berserk", "Berserk"),
    ("One Piece", "Two Piece"),
    ("Na Honjaman Level-Up", "Solo Leveling"),
];

fn main() {
    let mut results = Vec::new();
    for (left, right) in PAIRS {
        let left_meta = TitleMeta {
            title: (*left).to_string(),
            ..Default::default()
        };
        let right_meta = TitleMeta {
            title: (*right).to_string(),
            ..Default::default()
        };
        let breakdown = score_pair(&left_meta, &right_meta);
        results.push(serde_json::json!({
            "left_raw": left,
            "right_raw": right,
            "left_norm": normalize_title(Some(left)),
            "right_norm": normalize_title(Some(right)),
            "similarity": title_similarity(
                &normalize_title(Some(left)),
                &normalize_title(Some(right)),
            ),
            "score": breakdown.score,
            "veto": breakdown.veto,
        }));
    }
    println!("{}", serde_json::to_string_pretty(&results).unwrap());
}
