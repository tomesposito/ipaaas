# Issue #58 report — install help article mixed two incompatible owner-claim workflows

Cohesion review finding F11 (2026-12-26), verified and fixed 2027-01-01. Docs only; no code changed.

## The two mechanisms, as implemented

- Standalone enrollment (`tenant/identity.py`, form in `tenant/app.py`):
  `enroll()` records a fingerprint of an owner credential that was chosen
  before enrollment, and issues a one-time claim that expires five minutes
  later. `redeem()` succeeds only when the typed credential matches the
  enrolled fingerprint. The claim form asks for the provisioned VM
  identity, the one-time claim, and the owner credential. There is no
  recovery key and no credential choice on this screen.
  `docs/help-28-screenshots/claim-annotated.png` depicts this form
  (checked against the rendered form fields).
- Fleet invitation claim (`tenant/claim_guest.py`): `invitation()` issues
  an invitation that expires in 48 hours; the token travels inside the
  link, so there is nothing to paste. The owner sets an owner credential
  during the claim, is shown a recovery key ("Show backup key"), and only
  then claims. The machine fingerprint is shown as text on the screen.

The old article told the owner to open an invitation link, paste a
one-time claim, choose a credential, and save a recovery key — a sequence
neither implementation follows. Its install steps also ended at
upgrade-state init, which provisions and starts nothing, and the
operator guide presented `controller_acceptance.py` — which destroys
its test instance before returning — as the provisioning path.

## What changed

- `docs/help/install-errand.html`: the claim section is split in two.
  "Claim a workspace you installed yourself" carries the standalone steps
  and the annotated screenshot, states the five-minute expiry, and says
  the credential is the enrolled one, not a new choice, with no recovery
  key. "Claim a workspace that was set up for you" carries the fleet
  invitation steps (48-hour link, fingerprint check, set a credential,
  save the recovery key, claim) and notes its screens differ, so the
  standalone screenshot is not reused for it. The install section now
  says installing alone does not set up or start a workspace, and that
  the operator guide's practice run deletes its test workspaces.
  Sign-in wording covers both claim paths. Last-updated date moved to
  January 1, 2027.
- `docs/OPERATOR-GUIDE.md`: the controller acceptance section is now
  titled and described as a synthetic rehearsal that destroys its test
  tenants. A new "Provision a tenant that stays" section documents the
  fleet console (`tenant/fleet_ui.py`) path, whose tenants persist until
  the operator destroys them. A new "Enroll a standalone tenant" section
  documents the enrollment command, the pre-chosen credential, and the
  five-minute claim expiry. Command lines were checked against the
  argument parsers in `tenant/fleet_ui.py` and `tenant/app.py`.
- `docs/help/release-notes.html`: plain-language Fixed entry dated
  January 1, 2027.

## Verification

Full regression run from a clean clone of the fixed tree (acceptance,
reference suite, connector conformance, controller acceptance, drills);
results recorded in the sweep state and the closing issue comment.
