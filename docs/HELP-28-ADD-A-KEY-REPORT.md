# Help center backfill — "Add a key" article report

December 21, 2026. Second of five core-journey articles in the help center backfill.

## What shipped

- `docs/help/add-a-key.html` — the "Add a key" guide, in the help center shell the first help slice built. The help index already linked this title; the link now lands on a real page.
- Steps follow the Keys screen as it actually works: find the connection row and check its destination and scope, tick the Confirm box for that destination, select "Create synthetic test key," and the status changes to Connected. The guide is plain about what the screen shows — the key itself never appears on the screen and is never typed in. A short section covers Rotate key (replace with a fresh key) and Revoke key (disconnect).
- Screenshots in `docs/help-28-screenshots/`, captured from the real tenant app running on synthetic data:
  - `keys-before.png` — the Keys screen with no keys connected, clean original.
  - `keys-annotated.png` — a copy with numbered marks for the Confirm box and the Create synthetic test key button; the article's steps use the same numbers.
  - `keys-after.png` — the Keys screen after connecting the first connection, showing Connected with Rotate key and Revoke key.
  - `add-a-key-{1280,390}-{light,dark}.png` — the article itself at desktop and phone widths in both color schemes, checked visually.
- `docs/help/release-notes.html` — a New entry for December 21, 2026, in plain language, linking the guide.

## Verification

- Every step was walked against a served synthetic tenant: connecting changed the status to Connected and offered Rotate/Revoke; Rotate changed the stored key and the new key did not appear on the page; Revoke removed the key and the connection returned to Not connected. No secret value appeared in the Keys page HTML at any point.
- No tenant app code, broker, or any auth, schema, or data path changed — documents and screenshots only.
- Full regression from a clean clone is recorded in the sweep state for this run.
