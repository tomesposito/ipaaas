// Reference workload #1: scheduled two-system sync (CRM fixture -> warehouse fixture).
// One shared source compiled two ways for the B-01 spike:
//   native:  go build -o sync-native .
//   wasm:    GOOS=wasip1 GOARCH=wasm go build -o sync.wasm .
// Stdlib only, on purpose: dependency-lock behavior is part of the comparison.
package main

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"time"
)

// DEDUPE_KEEP is the patch-loop test knob: "latest" wins by updated_at.
// The patch test flips this single token to "first" and rebuilds both targets.
const dedupeKeep = "latest"

type Lead struct {
	ID        string `json:"id"`
	Email     string `json:"email"`
	Name      string `json:"name"`
	UpdatedAt string `json:"updated_at"`
}

type Checkpoint struct {
	CommittedCount int    `json:"committed_count"`
	Watermark      string `json:"watermark"`
}

func fail(code int, format string, args ...any) {
	fmt.Fprintf(os.Stderr, format+"\n", args...)
	os.Exit(code)
}

func main() {
	if len(os.Args) < 2 {
		fail(2, "usage: sync <workdir>")
	}
	base := os.Args[1]

	if os.Getenv("ATTEMPT_DENIED") == "1" {
		// Ungranted effect: read a file outside the workdir, bypassing any
		// application-level allowlist. What stops this (if anything) is the
		// runtime form's host, which is exactly what the spike measures.
		data, err := os.ReadFile("/etc/passwd")
		if err == nil {
			fmt.Printf("DENIED_EFFECT_SUCCEEDED bytes=%d\n", len(data))
			os.Exit(10)
		}
		fmt.Printf("DENIED_EFFECT_BLOCKED err=%v\n", err)
		os.Exit(11)
	}

	if d := os.Getenv("DELAY_MS"); d != "" {
		ms, _ := strconv.Atoi(d)
		time.Sleep(time.Duration(ms) * time.Millisecond)
	}

	raw, err := os.ReadFile(filepath.Join(base, "source.json"))
	if err != nil {
		fail(2, "read source: %v", err)
	}
	var src []Lead
	if err := json.Unmarshal(raw, &src); err != nil {
		fail(2, "parse source: %v", err)
	}
	fetched := len(src)

	// Dedupe on email; reject rows with no email.
	byEmail := map[string]Lead{}
	rejected, dupDropped := 0, 0
	for _, l := range src {
		if l.Email == "" {
			rejected++
			continue
		}
		prev, ok := byEmail[l.Email]
		if !ok {
			byEmail[l.Email] = l
			continue
		}
		dupDropped++
		if dedupeKeep == "latest" && l.UpdatedAt > prev.UpdatedAt {
			byEmail[l.Email] = l
		}
	}
	kept := make([]Lead, 0, len(byEmail))
	watermark := ""
	for _, l := range byEmail {
		kept = append(kept, l)
		if l.UpdatedAt > watermark {
			watermark = l.UpdatedAt
		}
	}
	sort.Slice(kept, func(i, j int) bool { return kept[i].Email < kept[j].Email })

	// Completeness check: every fetched row is kept, dropped as a dup, or rejected.
	if fetched != len(kept)+dupDropped+rejected {
		fail(2, "COMPLETENESS_FAIL fetched=%d kept=%d dup=%d rejected=%d", fetched, len(kept), dupDropped, rejected)
	}

	// Load existing destination (resume state).
	destPath := filepath.Join(base, "destination.json")
	var dest []Lead
	if raw, err := os.ReadFile(destPath); err == nil {
		_ = json.Unmarshal(raw, &dest)
	}
	committed := map[string]bool{}
	for _, l := range dest {
		committed[l.Email] = true
	}

	crashAfter := -1
	if c := os.Getenv("CRASH_AFTER"); c != "" {
		crashAfter, _ = strconv.Atoi(c)
	}

	committedNew, skippedResume := 0, 0
	writeState := func() {
		out, _ := json.MarshalIndent(dest, "", "  ")
		if err := os.WriteFile(destPath, out, 0o644); err != nil {
			fail(2, "write destination: %v", err)
		}
		cp := Checkpoint{CommittedCount: len(dest), Watermark: watermark}
		cpOut, _ := json.Marshal(cp)
		if err := os.WriteFile(filepath.Join(base, "checkpoint.json"), cpOut, 0o644); err != nil {
			fail(2, "write checkpoint: %v", err)
		}
	}
	for _, l := range kept {
		if committed[l.Email] {
			skippedResume++
			continue
		}
		dest = append(dest, l)
		committed[l.Email] = true
		committedNew++
		writeState() // checkpoint after every commit: a crash loses at most the in-flight record
		if crashAfter >= 0 && committedNew >= crashAfter {
			fmt.Printf("CRASH_SIMULATED after=%d\n", committedNew)
			os.Exit(3)
		}
	}

	summary := map[string]any{
		"fetched": fetched, "kept": len(kept), "duplicates_dropped": dupDropped,
		"rejected": rejected, "committed_new": committedNew,
		"skipped_resume": skippedResume, "destination_total": len(dest),
		"watermark": watermark, "completeness": "reconciled",
	}
	out, _ := json.Marshal(summary)
	fmt.Printf("SUMMARY %s\n", out)
}
