//! Типы API MangaFlow v2 — единый контракт бэкенда, воркеров и клиента.
//!
//! Зачем отдельный крейт: `docs/CONTRACTS.md` описывает 12 эндпоинтов и 27
//! таблиц. Пока типы жили только в Python-схемах, клиент и сервер расходились
//! молча — ровно так в v1 клиент звал `/title/{id}` вместо `/titles/{id}` и
//! получал 404 на каждой карточке. Здесь контракт — это код, который не
//! скомпилируется при расхождении.

use serde::{Deserialize, Serialize};

pub const API_VERSION: u32 = 2;

/// Префикс всех эндпоинтов, кроме `/health` и `/metrics`.
pub const API_PREFIX: &str = "/api/v1";

/// Ответ `/health`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct HealthResponse {
    pub status: String,
    pub version: String,
    pub api_version: u32,
    pub uptime_s: f64,
    pub database: String,
}

impl HealthResponse {
    pub fn ok(version: &str, uptime_s: f64) -> Self {
        Self {
            status: "ok".to_string(),
            version: version.to_string(),
            api_version: API_VERSION,
            uptime_s,
            database: "ok".to_string(),
        }
    }
}

/// Одна метрика Prometheus-совместимого вывода.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Metric {
    pub name: String,
    pub help: String,
    pub value: f64,
}

/// Ответ `/metrics` в текстовом формате Prometheus.
pub fn render_prometheus(metrics: &[Metric]) -> String {
    let mut out = String::new();
    for metric in metrics {
        out.push_str(&format!("# HELP {} {}\n", metric.name, metric.help));
        out.push_str(&format!("# TYPE {} gauge\n", metric.name));
        out.push_str(&format!("{} {}\n", metric.name, metric.value));
    }
    out
}

/// Универсальный конверт ошибки — совпадает с `app/core/errors.py`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ErrorResponse {
    pub detail: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub code: Option<String>,
}

impl ErrorResponse {
    pub fn new(detail: impl Into<String>) -> Self {
        Self {
            detail: detail.into(),
            code: None,
        }
    }

    pub fn with_code(detail: impl Into<String>, code: impl Into<String>) -> Self {
        Self {
            detail: detail.into(),
            code: Some(code.into()),
        }
    }
}

/// Запись каталога.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CatalogItem {
    /// Глобальный идентификатор вида `mangadex:<uuid>`.
    pub id: String,
    pub source_id: String,
    pub title: String,
    #[serde(default)]
    pub alt_titles: Vec<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cover_proxy_url: Option<String>,
}

/// Страница выдачи вместе с общим числом найденного.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CatalogPage {
    pub items: Vec<CatalogItem>,
    pub total: i64,
    pub page: u32,
    pub page_size: u32,
}

/// Идентификатор тайтла — единственная точка разбора `source:native`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct GlobalId {
    pub source: String,
    pub native: String,
}

impl GlobalId {
    /// Разбор `mangadex:32d76d19-…`. Двоеточие — единственный разделитель,
    /// поэтому native может содержать что угодно, кроме ведущего `source`.
    pub fn parse(raw: &str) -> Option<Self> {
        let (source, native) = raw.split_once(':')?;
        if source.is_empty() || native.is_empty() {
            return None;
        }
        Some(Self {
            source: source.to_string(),
            native: native.to_string(),
        })
    }

    pub fn encode(&self) -> String {
        format!("{}:{}", self.source, self.native)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn global_id_roundtrip() {
        let id = GlobalId::parse("mangadex:32d76d19-8a05-4db0-9fc2-e0b0648fe9d0").unwrap();
        assert_eq!(id.source, "mangadex");
        assert_eq!(id.native, "32d76d19-8a05-4db0-9fc2-e0b0648fe9d0");
        assert_eq!(id.encode(), "mangadex:32d76d19-8a05-4db0-9fc2-e0b0648fe9d0");
    }

    #[test]
    fn global_id_rejects_malformed() {
        assert!(GlobalId::parse("mangadex").is_none());
        assert!(GlobalId::parse(":native").is_none());
        assert!(GlobalId::parse("source:").is_none());
    }

    #[test]
    fn global_id_keeps_colons_inside_native() {
        let id = GlobalId::parse("plugin:a:b").unwrap();
        assert_eq!(id.source, "plugin");
        assert_eq!(id.native, "a:b");
    }

    #[test]
    fn prometheus_render_has_help_type_and_value() {
        let text = render_prometheus(&[Metric {
            name: "mangaflow_up".into(),
            help: "Service is up".into(),
            value: 1.0,
        }]);
        assert!(text.contains("# HELP mangaflow_up Service is up"));
        assert!(text.contains("# TYPE mangaflow_up gauge"));
        assert!(text.contains("mangaflow_up 1\n"));
    }

    #[test]
    fn error_response_serialises_without_empty_code() {
        let json = serde_json::to_string(&ErrorResponse::new("нет данных")).unwrap();
        assert_eq!(json, r#"{"detail":"нет данных"}"#);
        let with_code =
            serde_json::to_string(&ErrorResponse::with_code("нет", "source_unavailable")).unwrap();
        assert!(with_code.contains(r#""code":"source_unavailable""#));
    }

    #[test]
    fn health_ok_is_json_serialisable() {
        let json = serde_json::to_value(HealthResponse::ok("2.0.0", 12.5)).unwrap();
        assert_eq!(json["api_version"], 2);
        assert_eq!(json["status"], "ok");
    }
}
