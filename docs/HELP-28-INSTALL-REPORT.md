# Help center backfill — "Install Errand" article report

December 21, 2026. First of five core-journey articles in the help center backfill.

## What shipped

- `docs/help/install-errand.html` — the "Install Errand" guide, in the help center shell the first help slice built. The help index already linked this title; the link now lands on a real page.
- Steps follow the operator guide's Prerequisites and Install sections in substance: what the machine needs, getting the install files and the release number and fingerprint through a separate trusted channel, running the installer (fingerprint checked before unpacking, a repeat run returns the same folder), recording the install in the upgrade state file, then claiming the workspace and signing in. The article ends at a running, claimed workspace; upgrade, backup, and restore detail stays in the operator guide, linked at the end.
- Screenshots in `docs/help-28-screenshots/`, captured from the real tenant app running on synthetic data:
  - `claim.png` — the claim screen, clean original.
  - `claim-annotated.png` — a copy with numbered marks for the machine identity, the one-time claim value, the owner credential, and the Claim button; the article's claim steps use the same numbers.
  - `signin.png` — the owner sign in screen.
  - `install-errand-{1280,390}-{light,dark}.png` — the article itself at desktop and phone widths in both color schemes, checked visually.
- `docs/help/release-notes.html` — a New entry for December 21, 2026, in plain language, linking the guide.

## Verification

- Every step in the article was checked against the operator guide's Prerequisites and Install sections; the install commands in the article are the guide's commands.
- No tenant app code, broker, or any auth, schema, or data path changed — documents and screenshots only.
- Full regression from a clean clone is recorded in the sweep state for this run.
