use axum::{Json, extract::State};
use serde::Serialize;
use utoipa::ToSchema;
use utoipa_axum::{router::OpenApiRouter, routes};

use crate::AppState;

#[derive(Serialize, ToSchema, sqlx::FromRow)]
pub struct Item {
    pub sku: String,
    pub quantity: i32,
}

pub fn router() -> OpenApiRouter<AppState> {
    OpenApiRouter::new().routes(routes!(list_items))
}

#[utoipa::path(get, path = "", tag = "items", responses((status = 200, body = [Item])))]
async fn list_items(State(state): State<AppState>) -> Json<Vec<Item>> {
    let items = sqlx::query_as::<_, Item>("SELECT sku, quantity FROM items ORDER BY sku")
        .fetch_all(&state.db)
        .await
        .unwrap_or_default();
    Json(items)
}
