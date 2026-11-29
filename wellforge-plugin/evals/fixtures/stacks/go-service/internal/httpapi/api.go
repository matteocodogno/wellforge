// Package httpapi is the whole HTTP surface of the service.
package httpapi

import (
	"encoding/json"
	"log/slog"
	"net/http"
)

type route struct {
	method, pattern string
	handler         http.HandlerFunc
}

// routes is the single list of endpoints.
func routes() []route {
	return []route{
		{http.MethodGet, "/items", listItems},
	}
}

// New returns the service's handler.
func New(logger *slog.Logger) http.Handler {
	mux := http.NewServeMux()
	for _, rt := range routes() {
		mux.Handle(rt.method+" "+rt.pattern, rt.handler)
	}
	logger.Debug("routes registered", "count", len(routes()))
	return mux
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
}
