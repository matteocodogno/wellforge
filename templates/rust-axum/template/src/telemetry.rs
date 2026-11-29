use tracing_subscriber::EnvFilter;

/// Structured logs to stdout. `RUST_LOG` wins over `LOG_LEVEL` when set, so a single module
/// can be turned up without changing the service's configuration.
pub fn init(log_level: &str) {
    let filter = EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new(log_level));
    tracing_subscriber::fmt().with_env_filter(filter).init();
}
