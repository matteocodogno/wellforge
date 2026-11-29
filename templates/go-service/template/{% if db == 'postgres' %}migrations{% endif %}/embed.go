// Package migrations embeds the goose migrations, so the binary applies them at startup and
// the integration tests apply the same files — there is no second copy to drift.
package migrations

import "embed"

// FS holds every migrations/<version>_<name>.sql file.
//
//go:embed *.sql
var FS embed.FS
