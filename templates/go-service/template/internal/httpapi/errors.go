package httpapi

import (
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
)

// Error is a failure the caller can act on: it carries its status and a stable code.
// Anything else a handler returns is a 500 whose cause is logged and never sent.
type Error struct {
	Status  int
	Code    string
	Message string
}

func (e *Error) Error() string { return e.Message }

// NotFound is a 404 naming the resource and the id that was asked for.
func NotFound(resource string, id any) *Error {
	return &Error{Status: http.StatusNotFound, Code: "not_found", Message: fmt.Sprintf("%s not found: %v", resource, id)}
}

// Invalid is a 400: the request was understood and is wrong.
func Invalid(message string) *Error {
	return &Error{Status: http.StatusBadRequest, Code: "validation_failed", Message: message}
}

// ErrorBody is the shape of every error response (components/schemas/Error in openapi.json).
type ErrorBody struct {
	Error   string `json:"error"`
	Message string `json:"message"`
}

// handlerFunc is a handler that may fail; handle turns its error into the response.
type handlerFunc func(http.ResponseWriter, *http.Request) error

func handle(logger *slog.Logger, h handlerFunc) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if err := h(w, r); err != nil {
			writeError(w, r, logger, err)
		}
	})
}

func writeError(w http.ResponseWriter, r *http.Request, logger *slog.Logger, err error) {
	if apiErr, ok := errors.AsType[*Error](err); ok {
		writeJSON(w, apiErr.Status, ErrorBody{Error: apiErr.Code, Message: apiErr.Message})
		return
	}
	// A server error says nothing about its cause to the caller; the log says everything.
	logger.ErrorContext(r.Context(), "request failed", "method", r.Method, "path", r.URL.Path, "error", err)
	writeJSON(w, http.StatusInternalServerError, ErrorBody{Error: "internal", Message: "internal server error"})
}

func writeJSON(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	// The status line is already sent: an encoding failure here can only be a client gone away.
	_ = json.NewEncoder(w).Encode(body)
}
