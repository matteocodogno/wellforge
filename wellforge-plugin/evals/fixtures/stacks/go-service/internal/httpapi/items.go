package httpapi

import "net/http"

// Item is one stocked product.
type Item struct {
	SKU      string `json:"sku"`
	Quantity int    `json:"quantity"`
}

func listItems(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, []Item{{SKU: "ABC", Quantity: 3}})
}
