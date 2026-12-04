// Prepare invoice drafts for review. Only the broker can stage a displayed draft.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
)

type Draft struct {
	Invoice  string `json:"invoice"`
	Payee    string `json:"payee"`
	Currency string `json:"currency"`
	Amount   int64  `json:"amount_minor"`
}

func write(base, file string, value any) error {
	raw, err := json.Marshal(value)
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(base, file), raw, 0600)
}

func run(base string) error {
	raw, err := os.ReadFile(filepath.Join(base, "source.json"))
	if err != nil {
		return err
	}
	var invoices []Draft
	if err := json.Unmarshal(raw, &invoices); err != nil {
		return err
	}
	drafts := []Draft{}
	for _, d := range invoices {
		if d.Invoice != "" && d.Payee != "" && d.Currency == "USD" && d.Amount > 0 {
			drafts = append(drafts, d)
		}
	}
	if err := write(base, "destination.json", drafts); err != nil {
		return err
	}
	return write(base, "summary.json", map[string]int{"fetched": len(invoices), "kept": len(drafts),
		"rejected": len(invoices) - len(drafts)})
}

func main() {
	if err := run(os.Args[1]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(2)
	}
}
