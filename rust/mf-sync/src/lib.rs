//! Синхронизация Android ↔ Desktop — порт `backend/app/services/sync.py`.
//!
//! Правило из `docs/CONTRACTS.md`: если два устройства записали одно и то же
//! поле в пределах `SYNC_SKEW_SECONDS`, автоматически выбирать победителя
//! НЕЛЬЗЯ — правки могли быть одновременными и независимыми. Такая пара
//! помечается `conflict: true` и уходит в `/sync/resolve`, где человек выбирает
//! сторону. За пределами окна работает last-write-wins: часы рассинхронизированы
//! настолько, что порядок правок установлен достоверно.

use serde::{Deserialize, Serialize};
use time::OffsetDateTime;

/// Окно, внутри которого правки считаются одновременными.
pub const SYNC_SKEW_SECONDS: i64 = 300;

/// Что делать с входящей правкой относительно уже сохранённой.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SyncOutcome {
    /// Входящая новее за пределами окна — принимаем её.
    Accept,
    /// Правки в пределах окна — автослияния нет, нужен выбор пользователя.
    Conflict,
    /// Сохранённая новее за пределами окна — входящую игнорируем.
    Ignore,
}

/// Правки пришли из одного окна (правки одновременные и независимые).
pub fn within_skew(existing: OffsetDateTime, incoming: OffsetDateTime, skew_seconds: i64) -> bool {
    (existing - incoming).whole_seconds().abs() <= skew_seconds
}

/// Решение по одной паре «сохранённое ↔ входящее».
///
/// `device_id` добавлен не для красоты: правка, пришедшая с ТОГО ЖЕ устройства,
/// не может быть конфликтом с самой собой — это ретрай или повторная отправка
/// после обрыва связи, и его надо применять, а не поднимать ложный конфликт.
pub fn resolve(
    existing_at: OffsetDateTime,
    existing_device: &str,
    incoming_at: OffsetDateTime,
    incoming_device: &str,
    skew_seconds: i64,
) -> SyncOutcome {
    if existing_device == incoming_device {
        return if incoming_at >= existing_at {
            SyncOutcome::Accept
        } else {
            SyncOutcome::Ignore
        };
    }
    if within_skew(existing_at, incoming_at, skew_seconds) {
        SyncOutcome::Conflict
    } else if incoming_at > existing_at {
        SyncOutcome::Accept
    } else {
        SyncOutcome::Ignore
    }
}

/// Снимок состояния для `ETag`: одинаковое содержимое — одинаковый тег.
///
/// Считаем по отсортированным парам «ключ=значение», иначе порядок обхода
/// менял бы тег и вызывал бессмысленные полные выгрузки на клиент.
pub fn state_etag(entries: &[(String, String)]) -> String {
    let mut sorted: Vec<&(String, String)> = entries.iter().collect();
    sorted.sort();
    let mut hasher = Fnv1a::new();
    for (key, value) in sorted {
        hasher.write(key.as_bytes());
        hasher.write(b"=");
        hasher.write(value.as_bytes());
        // Разделитель обязателен: без него пары ("a","b") и ("ab","") дали бы
        // один и тот же тег и клиент не увидел бы изменение.
        hasher.write(b"\n");
    }
    format!("W/\"{:016x}\"", hasher.finish())
}

/// FNV-1a: детерминированный хэш без внешних зависимостей.
///
/// Криптостойкость здесь не нужна — тег лишь сравнивается на равенство, — а
/// стабильность между запусками и платформами нужна.
struct Fnv1a(u64);

impl Fnv1a {
    fn new() -> Self {
        Self(0xcbf2_9ce4_8422_2325)
    }

    fn write(&mut self, bytes: &[u8]) {
        for byte in bytes {
            self.0 ^= u64::from(*byte);
            self.0 = self.0.wrapping_mul(0x0000_0100_0000_01b3);
        }
    }

    fn finish(&self) -> u64 {
        self.0
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use time::Duration;

    fn at(seconds: i64) -> OffsetDateTime {
        OffsetDateTime::from_unix_timestamp(1_700_000_000 + seconds)
            .expect("валидная метка времени")
    }

    #[test]
    fn skew_defaults_to_five_minutes() {
        assert_eq!(SYNC_SKEW_SECONDS, 300);
    }

    #[test]
    fn within_skew_is_symmetric() {
        assert!(within_skew(at(0), at(299), SYNC_SKEW_SECONDS));
        assert!(within_skew(at(299), at(0), SYNC_SKEW_SECONDS));
        assert!(within_skew(at(0), at(300), SYNC_SKEW_SECONDS));
        assert!(!within_skew(at(0), at(301), SYNC_SKEW_SECONDS));
    }

    #[test]
    fn edits_from_different_devices_inside_the_window_conflict() {
        assert_eq!(
            resolve(at(0), "phone", at(60), "desktop", SYNC_SKEW_SECONDS),
            SyncOutcome::Conflict
        );
    }

    #[test]
    fn newer_edit_outside_the_window_wins() {
        assert_eq!(
            resolve(at(0), "phone", at(1000), "desktop", SYNC_SKEW_SECONDS),
            SyncOutcome::Accept
        );
    }

    #[test]
    fn older_edit_outside_the_window_is_ignored() {
        assert_eq!(
            resolve(at(1000), "phone", at(0), "desktop", SYNC_SKEW_SECONDS),
            SyncOutcome::Ignore
        );
    }

    #[test]
    fn same_device_retry_is_not_a_conflict() {
        // Повторная отправка той же правки после обрыва связи.
        assert_eq!(
            resolve(at(0), "phone", at(10), "phone", SYNC_SKEW_SECONDS),
            SyncOutcome::Accept
        );
        // Устаревшая правка с того же устройства отбрасывается.
        assert_eq!(
            resolve(at(100), "phone", at(10), "phone", SYNC_SKEW_SECONDS),
            SyncOutcome::Ignore
        );
    }

    #[test]
    fn same_instant_from_same_device_is_accepted_not_ignored() {
        // Граница: равенство меток не должно отбрасывать правку.
        assert_eq!(
            resolve(at(5), "phone", at(5), "phone", SYNC_SKEW_SECONDS),
            SyncOutcome::Accept
        );
    }

    #[test]
    fn duration_arithmetic_matches_the_contract() {
        assert_eq!((at(300) - at(0)), Duration::seconds(300));
    }

    #[test]
    fn etag_is_stable_regardless_of_entry_order() {
        let a = vec![
            ("b".to_string(), "2".to_string()),
            ("a".to_string(), "1".to_string()),
        ];
        let b = vec![
            ("a".to_string(), "1".to_string()),
            ("b".to_string(), "2".to_string()),
        ];
        assert_eq!(state_etag(&a), state_etag(&b));
    }

    #[test]
    fn etag_changes_with_content() {
        let a = vec![("a".to_string(), "1".to_string())];
        let b = vec![("a".to_string(), "2".to_string())];
        assert_ne!(state_etag(&a), state_etag(&b));
        assert!(state_etag(&a).starts_with("W/\""));
    }

    #[test]
    fn etag_does_not_collide_on_key_value_boundary() {
        // "a"+"b" не должен давать тот же тег, что "ab"+"".
        let a = vec![("a".to_string(), "b".to_string())];
        let b = vec![("ab".to_string(), String::new())];
        assert_ne!(state_etag(&a), state_etag(&b));
    }
}
