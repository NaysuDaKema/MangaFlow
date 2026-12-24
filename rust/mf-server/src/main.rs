//! Rust-бэкенд MangaFlow v2 на Axum — каркас этапа E2.
//!
//! Что уже есть: рабочее приложение с `/health` и `/metrics`, и маршруты
//! объявлены ровно теми путями, что в `docs/CONTRACTS.md`. Остальные десять
//! эндпоинтов этапа E2 здесь намеренно отсутствуют: пустой заглушки-хендлер,
//! возвращающий `200 {}`, достаточно, чтобы CI стал зелёным, и при этом врёт
//! клиенту. Лучше честный `404`, чем фиктивный успех.

use std::sync::OnceLock;
use std::time::Instant;

use axum::extract::State;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use mf_contracts::{render_prometheus, ErrorResponse, HealthResponse, Metric, API_PREFIX};

/// Общее состояние: время старта нужно для `uptime_s`.
#[derive(Clone)]
pub struct AppState {
    started: Instant,
    version: &'static str,
}

impl AppState {
    pub fn new(version: &'static str) -> Self {
        Self {
            started: Instant::now(),
            version,
        }
    }

    pub fn uptime_seconds(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }
}

/// `GET /health` — плюс дубль под `/api/v1/health`, как в v1: клиенты и
/// балансировщики исторически стучатся по обоим путям.
async fn health(State(state): State<AppState>) -> Json<HealthResponse> {
    Json(HealthResponse::ok(state.version, state.uptime_seconds()))
}

/// `GET /metrics` в формате Prometheus.
async fn metrics(State(state): State<AppState>) -> Response {
    let payload = vec![
        Metric {
            name: "mangaflow_up".to_string(),
            help: "1 while the backend process is serving requests".to_string(),
            value: 1.0,
        },
        Metric {
            name: "mangaflow_uptime_seconds".to_string(),
            help: "Seconds since the process started".to_string(),
            value: state.uptime_seconds(),
        },
        Metric {
            name: "mangaflow_api_version".to_string(),
            help: "Served API version".to_string(),
            value: f64::from(mf_contracts::API_VERSION),
        },
    ];
    (
        StatusCode::OK,
        [("content-type", "text/plain; version=0.0.4")],
        render_prometheus(&payload),
    )
        .into_response()
}

/// Заглушка для ещё не перенесённых эндпоинтов: честный `501`, а не пустой `200`.
async fn not_implemented() -> Response {
    (
        StatusCode::NOT_IMPLEMENTED,
        Json(ErrorResponse::with_code(
            "Этот эндпоинт ещё не перенесён на Rust (этап E2 в работе).",
            "not_implemented",
        )),
    )
        .into_response()
}

/// Собирает приложение. Вынесено из `main`, чтобы тесты поднимали тот же роутер,
/// который уходит в прод.
pub fn build_router(state: AppState) -> Router {
    let mut router = Router::new()
        .route("/health", get(health))
        .route("/metrics", get(metrics))
        .route(&format!("{API_PREFIX}/health"), get(health))
        .route(&format!("{API_PREFIX}/metrics"), get(metrics));

    // Объявлены заранее, чтобы контракт был виден в коде целиком, но отвечают
    // 501 до переноса — см. комментарий в шапке файла.
    for path in [
        "/catalog",
        "/titles/{title_id}",
        "/chapters/{chapter_id}",
        "/pages",
        "/translate",
        "/auth/local",
        "/updates",
        "/subscriptions",
        "/sync/state",
        "/plugins",
    ] {
        router = router.route(
            &format!("{API_PREFIX}{path}"),
            get(not_implemented).post(not_implemented),
        );
    }

    router.with_state(state)
}

fn version() -> &'static str {
    static VERSION: OnceLock<String> = OnceLock::new();
    VERSION.get_or_init(|| env!("CARGO_PKG_VERSION").to_string())
}

#[tokio::main]
async fn main() {
    let port: u16 = std::env::var("MF_PORT")
        .ok()
        .and_then(|value| value.parse().ok())
        .unwrap_or(8000);
    let state = AppState::new(version());
    let app = build_router(state);

    let address = format!("0.0.0.0:{port}");
    let listener = match tokio::net::TcpListener::bind(&address).await {
        Ok(listener) => listener,
        Err(error) => {
            eprintln!("не удалось занять {address}: {error}");
            std::process::exit(1);
        }
    };
    println!("mf-server слушает http://{address}");
    if let Err(error) = axum::serve(listener, app).await {
        eprintln!("сервер остановлен: {error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn health_reports_the_contract_version() {
        let state = AppState::new("2.0.0");
        let response = mf_contracts::HealthResponse::ok("2.0.0", state.uptime_seconds());
        assert_eq!(response.api_version, 2);
        assert_eq!(response.status, "ok");
        assert_eq!(response.database, "ok");
    }

    #[test]
    fn router_contains_both_health_paths() {
        // Оба пути обязаны быть: `/health` для инфраструктуры, `/api/v1/health`
        // для клиента. Проверяем по таблице маршрутов, а не по вере.
        let router = build_router(AppState::new("2.0.0"));
        let debug = format!("{router:?}");
        assert!(debug.contains("/health"), "нет /health: {debug}");
        assert!(debug.contains("/metrics"), "нет /metrics: {debug}");
        assert!(
            debug.contains("/api/v1/health"),
            "нет /api/v1/health: {debug}"
        );
        for path in ["/api/v1/catalog", "/api/v1/titles", "/api/v1/sync/state"] {
            assert!(debug.contains(path), "маршрут {path} не объявлен");
        }
    }

    #[test]
    fn uptime_grows() {
        let state = AppState::new("2.0.0");
        std::thread::sleep(std::time::Duration::from_millis(5));
        assert!(state.uptime_seconds() > 0.0);
    }
}
