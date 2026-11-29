// Command server wires the process; everything testable is in internal/.
package main

import (
	"log/slog"
	"net/http"
	"os"
	"time"

	"example.com/inventory/internal/httpapi"
)

func main() {
	logger := slog.New(slog.NewJSONHandler(os.Stdout, nil))
	srv := &http.Server{Addr: ":3000", Handler: httpapi.New(logger), ReadHeaderTimeout: 10 * time.Second}
	if err := srv.ListenAndServe(); err != nil {
		logger.Error("server stopped", "error", err)
		os.Exit(1)
	}
}
