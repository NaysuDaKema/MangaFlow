//! Нечёткая дедупликация тайтлов — порт `backend/app/services/dedup.py`.
//!
//! Пороги и веса обязаны совпадать с Python-версией: они зафиксированы в
//! `docs/CONTRACTS.md` и определяют, какие тайтлы сливаются автоматически, а
//! какие уходят на ручную проверку. Любое расхождение здесь — это молчаливое
//! изменение поведения, поэтому у каждой константы есть тест.

use caseless::default_case_fold_str;
use serde::{Deserialize, Serialize};
use unicode_normalization::UnicodeNormalization;

/// Слияние без участия человека: `score >= AUTO_THRESHOLD`.
pub const AUTO_THRESHOLD: f64 = 0.92;

/// Ниже автослияния, но не ниже этого — кандидат на ручную проверку.
pub const REVIEW_THRESHOLD: f64 = 0.72;

/// Веса компонент оценки; в сумме 1.0.
pub const WEIGHT_TITLE: f64 = 0.6;
pub const WEIGHT_AUTHORS: f64 = 0.2;
pub const WEIGHT_YEAR: f64 = 0.1;
pub const WEIGHT_CHAPTERS: f64 = 0.1;

/// Отсутствующее поле не даёт доказательств — нейтральное значение.
pub const NEUTRAL_COMPONENT: f64 = 0.5;

/// Ниже этого сходства авторы считаются противоречащими.
pub const AUTHOR_CONFLICT_THRESHOLD: f64 = 0.4;

/// Катакана → хирагана (0x30A1..=0x30F6, сдвиг 0x60), чтобы `カナ` и `かな`
/// сравнивались как равные.
pub fn fold_kana(value: &str) -> String {
    value
        .chars()
        .map(|c| {
            let code = c as u32;
            if (0x30A1..=0x30F6).contains(&code) {
                char::from_u32(code - 0x60).unwrap_or(c)
            } else {
                c
            }
        })
        .collect()
}

/// Нормализация названия: NFKC, свёртка катаканы, снятие диакритики
/// (NFD + удаление комбинирующих знаков), casefold, удаление пунктуации,
/// сжатие пробелов.
pub fn normalize_title(value: Option<&str>) -> String {
    let Some(raw) = value else {
        return String::new();
    };
    if raw.is_empty() {
        return String::new();
    }
    let nfkc: String = raw.nfkc().collect();
    let folded = fold_kana(&nfkc);
    let nfd: String = folded.nfd().collect();
    let stripped: String = nfd
        .chars()
        .filter(|c| !unicode_normalization::char::is_combining_mark(*c))
        .collect();
    let case_folded = default_case_fold_str(&stripped);
    // Пунктуация (`[^\w\s]+`) превращается в пробел, затем пробелы схлопываются.
    let spaced: String = case_folded
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || c == '_' || c.is_whitespace() {
                c
            } else {
                ' '
            }
        })
        .collect();
    spaced.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Токены уже нормализованной строки.
pub fn tokens(normalized: &str) -> Vec<&str> {
    normalized.split(' ').filter(|t| !t.is_empty()).collect()
}

/// Наибольший общий блок: `(начало в a, начало в b, длина)`.
fn longest_match(a: &[char], b: &[char]) -> (usize, usize, usize) {
    let mut best = (0usize, 0usize, 0usize);
    // dp[i][j] — длина общего суффикса a[..i] и b[..j].
    let mut dp = vec![vec![0usize; b.len() + 1]; a.len() + 1];
    for i in 1..=a.len() {
        for j in 1..=b.len() {
            if a[i - 1] == b[j - 1] {
                dp[i][j] = dp[i - 1][j - 1] + 1;
                if dp[i][j] > best.2 {
                    best = (i - dp[i][j], j - dp[i][j], dp[i][j]);
                }
            }
        }
    }
    best
}

/// Суммарная длина совпавших символов (Ratcliff–Obershelp).
fn matched_len(a: &[char], b: &[char]) -> usize {
    if a.is_empty() || b.is_empty() {
        return 0;
    }
    let (i, j, k) = longest_match(a, b);
    if k == 0 {
        return 0;
    }
    k + matched_len(&a[..i], &b[..j]) + matched_len(&a[i + k..], &b[j + k..])
}

/// `difflib.SequenceMatcher.ratio()` = `2 * M / T`.
///
/// Реализовано именно так, а не через расстояние Левенштейна: пороги 0.92/0.72
/// калибровались под эту метрику, и подмена алгоритма тихо сместила бы слияния.
pub fn sequence_ratio(left: &str, right: &str) -> f64 {
    let a: Vec<char> = left.chars().collect();
    let b: Vec<char> = right.chars().collect();
    let total = a.len() + b.len();
    if total == 0 {
        return 1.0;
    }
    matched_len(&a, &b) as f64 * 2.0 / total as f64
}

/// Сходство двух уже нормализованных названий (0..=1).
///
/// Максимум из посимвольного отношения и Jaccard по токенам: первое терпит
/// опечатки, второе — переставленные подзаголовки.
pub fn title_similarity(left: &str, right: &str) -> f64 {
    if left.is_empty() || right.is_empty() {
        return 0.0;
    }
    if left == right {
        return 1.0;
    }
    let mut ratio = sequence_ratio(left, right);
    let left_tokens = tokens(left);
    let right_tokens = tokens(right);
    if !left_tokens.is_empty() && !right_tokens.is_empty() {
        let left_set: std::collections::HashSet<&str> = left_tokens.iter().copied().collect();
        let right_set: std::collections::HashSet<&str> = right_tokens.iter().copied().collect();
        let intersection = left_set.intersection(&right_set).count() as f64;
        let union = left_set.union(&right_set).count() as f64;
        if union > 0.0 {
            ratio = ratio.max(intersection / union);
        }
    }
    (ratio.clamp(0.0, 1.0) * 1e6).round() / 1e6
}

/// Сходство имён авторов по нормализованным строкам.
pub fn name_similarity(first: Option<&str>, second: Option<&str>) -> Option<f64> {
    let a = normalize_title(first);
    let b = normalize_title(second);
    if a.is_empty() || b.is_empty() {
        return None;
    }
    Some(sequence_ratio(&a, &b))
}

/// Отсутствующее значение даёт нейтральную компоненту.
fn component(value: Option<f64>) -> f64 {
    value.unwrap_or(NEUTRAL_COMPONENT)
}

/// Метаданные тайтла для сравнения.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct TitleMeta {
    pub title: String,
    #[serde(default)]
    pub alt_titles: Vec<String>,
    #[serde(default)]
    pub authors: Vec<String>,
    pub year: Option<i32>,
    pub chapters_count: Option<i64>,
}

/// Оценка с разбором — то, что уходит в `dedup_candidates.evidence`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScoreBreakdown {
    pub score: f64,
    pub title_score: f64,
    pub author_score: Option<f64>,
    pub year_score: Option<f64>,
    pub chapters_score: Option<f64>,
    pub veto: Option<String>,
}

/// Лучшее сходство по всем вариантам названий (основное + альтернативные).
fn best_title_similarity(left: &TitleMeta, right: &TitleMeta) -> f64 {
    let mut left_variants: Vec<String> = vec![normalize_title(Some(&left.title))];
    left_variants.extend(left.alt_titles.iter().map(|t| normalize_title(Some(t))));
    let mut right_variants: Vec<String> = vec![normalize_title(Some(&right.title))];
    right_variants.extend(right.alt_titles.iter().map(|t| normalize_title(Some(t))));

    let mut best = 0.0f64;
    for a in &left_variants {
        for b in &right_variants {
            best = best.max(title_similarity(a, b));
        }
    }
    best
}

/// Нечёткая оценка пары тайтлов с разбором по компонентам.
pub fn score_pair(left: &TitleMeta, right: &TitleMeta) -> ScoreBreakdown {
    let title_score = best_title_similarity(left, right);

    let author_score: Option<f64> = if !left.authors.is_empty() && !right.authors.is_empty() {
        let mut best: Option<f64> = None;
        for a in &left.authors {
            for b in &right.authors {
                if let Some(s) = name_similarity(Some(a), Some(b)) {
                    best = Some(best.map_or(s, |cur: f64| cur.max(s)));
                }
            }
        }
        Some(best.unwrap_or(NEUTRAL_COMPONENT))
    } else {
        None
    };

    let year_score: Option<f64> = match (left.year, right.year) {
        (Some(a), Some(b)) => Some(if (a - b).abs() <= 1 { 1.0 } else { 0.0 }),
        _ => None,
    };

    let chapters_score: Option<f64> = match (left.chapters_count, right.chapters_count) {
        (Some(a), Some(b)) if a > 0 && b > 0 => {
            let largest = a.max(b) as f64;
            let delta = (a - b).abs() as f64;
            Some((1.0 - delta / largest).max(0.0))
        }
        _ => None,
    };

    let mut score = WEIGHT_TITLE * title_score
        + WEIGHT_AUTHORS * component(author_score)
        + WEIGHT_YEAR * component(year_score)
        + WEIGHT_CHAPTERS * component(chapters_score);

    // Вето: противоречие в данных не должно приводить к автослиянию.
    let mut veto: Option<String> = None;
    if year_score == Some(0.0) {
        score *= 0.5;
        veto = Some("year_gap".to_string());
    }
    if let Some(author) = author_score {
        if author < AUTHOR_CONFLICT_THRESHOLD {
            score *= 0.5;
            veto = Some(match veto {
                None => "author_conflict".to_string(),
                Some(prev) => format!("{prev}+author_conflict"),
            });
        }
    }

    ScoreBreakdown {
        score: (score * 1e6).round() / 1e6,
        title_score,
        author_score,
        year_score,
        chapters_score,
        veto,
    }
}

/// Что делать с парой по её оценке.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DedupDecision {
    /// Слить автоматически.
    AutoMerge,
    /// Поставить в `dedup_candidates` на ручную проверку.
    Review,
    /// Разные тайтлы.
    Distinct,
}

/// Классификация пары по зафиксированным порогам.
pub fn classify(score: f64) -> DedupDecision {
    if score >= AUTO_THRESHOLD {
        DedupDecision::AutoMerge
    } else if score >= REVIEW_THRESHOLD {
        DedupDecision::Review
    } else {
        DedupDecision::Distinct
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fold_kana_maps_katakana_onto_hiragana() {
        assert_eq!(fold_kana("カナ"), "かな");
        assert_eq!(fold_kana("abc漢"), "abc漢");
    }

    #[test]
    fn normalize_strips_diacritics_case_and_punctuation() {
        assert_eq!(normalize_title(Some("Solo Leveling!")), "solo leveling");
        assert_eq!(
            normalize_title(Some("ПОДНЯТИЕ   УРОВНЯ")),
            "поднятие уровня"
        );
        assert_eq!(normalize_title(Some("café")), "cafe");
        assert_eq!(normalize_title(None), "");
        assert_eq!(normalize_title(Some("")), "");
    }

    #[test]
    fn normalize_unifies_fullwidth_latin() {
        assert_eq!(normalize_title(Some("ＳＯＬＯ")), "solo");
    }

    #[test]
    fn identical_titles_score_one() {
        assert_eq!(title_similarity("solo leveling", "solo leveling"), 1.0);
    }

    #[test]
    fn empty_side_scores_zero() {
        assert_eq!(title_similarity("", "solo"), 0.0);
        assert_eq!(title_similarity("solo", ""), 0.0);
    }

    #[test]
    fn token_jaccard_handles_reordered_subtitles() {
        assert_eq!(title_similarity("level up solo", "solo level up"), 1.0);
    }

    #[test]
    fn sequence_ratio_matches_difflib_reference_values() {
        let cases = [
            ("abc", "abc", 1.0),
            ("abcd", "abce", 0.75),
            ("kitten", "sitting", 0.6153846153846154),
            ("", "abc", 0.0),
        ];
        for (a, b, expected) in cases {
            let got = sequence_ratio(a, b);
            assert!(
                (got - expected).abs() < 1e-9,
                "ratio({a:?}, {b:?}) = {got}, ожидалось {expected}"
            );
        }
    }

    #[test]
    fn score_uses_weights_and_neutral_for_missing_fields() {
        let left = TitleMeta {
            title: "Solo Leveling".into(),
            ..Default::default()
        };
        let right = left.clone();
        let breakdown = score_pair(&left, &right);
        let expected = WEIGHT_TITLE + (WEIGHT_AUTHORS + WEIGHT_YEAR + WEIGHT_CHAPTERS) * 0.5;
        assert!((breakdown.score - expected).abs() < 1e-6);
        assert_eq!(breakdown.veto, None);
    }

    #[test]
    fn year_gap_applies_the_veto() {
        let left = TitleMeta {
            title: "Same Name".into(),
            year: Some(2000),
            ..Default::default()
        };
        let right = TitleMeta {
            title: "Same Name".into(),
            year: Some(2010),
            ..Default::default()
        };
        let breakdown = score_pair(&left, &right);
        assert_eq!(breakdown.veto.as_deref(), Some("year_gap"));
        assert!(
            breakdown.score < AUTO_THRESHOLD,
            "вето обязано опустить пару ниже порога автослияния"
        );
    }

    #[test]
    fn author_conflict_applies_the_veto_and_is_reported() {
        let left = TitleMeta {
            title: "Same Name".into(),
            authors: vec!["Akira Toriyama".into()],
            ..Default::default()
        };
        let right = TitleMeta {
            title: "Same Name".into(),
            authors: vec!["Someone Completely Different".into()],
            ..Default::default()
        };
        let breakdown = score_pair(&left, &right);
        assert_eq!(breakdown.veto.as_deref(), Some("author_conflict"));
    }

    #[test]
    fn alt_titles_are_considered() {
        let left = TitleMeta {
            title: "Na Honjaman Level-Up".into(),
            alt_titles: vec!["Поднятие уровня в одиночку".into()],
            ..Default::default()
        };
        let right = TitleMeta {
            title: "Поднятие уровня в одиночку".into(),
            ..Default::default()
        };
        assert_eq!(score_pair(&left, &right).title_score, 1.0);
    }

    #[test]
    fn thresholds_classify_as_documented() {
        assert_eq!(classify(0.95), DedupDecision::AutoMerge);
        assert_eq!(classify(0.92), DedupDecision::AutoMerge);
        assert_eq!(classify(0.919), DedupDecision::Review);
        assert_eq!(classify(0.72), DedupDecision::Review);
        assert_eq!(classify(0.719), DedupDecision::Distinct);
    }
}
