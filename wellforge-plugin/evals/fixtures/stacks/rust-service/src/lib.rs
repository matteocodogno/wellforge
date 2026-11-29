pub mod routes;

use axum::Router;
use sqlx::PgPool;
use utoipa_axum::router::OpenApiRouter;

#[derive(Clone)]
pub struct AppState {
    pub db: PgPool,
}

pub fn app(state: AppState) -> Router {
    let (router, _api) = OpenApiRouter::new().merge(routes::router()).split_for_parts();
    router.with_state(state)
}
