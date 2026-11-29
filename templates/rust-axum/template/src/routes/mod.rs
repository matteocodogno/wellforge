mod health;

use utoipa_axum::router::OpenApiRouter;

use crate::AppState;

/// Every route of the service, each registered with its OpenAPI path.
pub fn router() -> OpenApiRouter<AppState> {
    OpenApiRouter::new().nest("/health", health::router())
}
