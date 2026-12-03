# ipaaas

**ipaaas** is the working name (a clever brand name comes later) for an open source integration platform as an agentic service: iPaaS, with the extra "a" for agentic.

## What it is

An open source platform that other people can take and run themselves:

- A **controller** that provisions one sovereign VM per tenant — and then cannot see into it. The controller handles VM lifecycle only (create, start, stop, destroy, version rollout) and sees lifecycle metadata only: running or stopped, agent/image version, a heartbeat, and resource usage.
- On each tenant VM, a **thinned integration agent** whose whole job is integrations. It compiles a plain-language ask in chat into a real, pinned job — code, dependencies, connector versions, and schedule bound to an approved manifest.
- **Boring code runs the jobs.** A recurring job runs as a pinned artifact with no model in the loop. The agent wakes only for three things: a new ask, an exception its jobs cannot handle, and a drift signal.
- The tenant UI is three things, served from the tenant VM itself: **Chat** (the landing screen, with a status strip), **Jobs** (each job with its runs inside it), and **Keys** (connect, rotate, and revoke credentials, which live only in that VM's vault).

Jobs are registered through the VM's local scheduler API. Everything a tenant does — jobs, data, keys, logs, memory — stays on the tenant's VM, except for the disclosed model and memory services described in the solution design.

## What it is not

- Not a hosted product. There is no paid layer for v1: no hosted controller, no meter, no billing.
- Not a shared runtime. Tenants are not multi-tenanted together; isolation is a machine boundary, not a database rule.
- Not a visual integration builder. Building happens in chat; managing happens in the Jobs and Keys lists.
- Not built for one tenant, one vendor pair, or one job. Specific integrations live in connectors and reference workloads, which are examples and conformance tests, not the product.

## Status

Design stage. The design of record, the ruled decisions, the flow walkthrough, and the build queue are in [`docs/`](docs/). No code yet — the build queue (`docs/BUILD-QUEUE.md`) starts with this repo (B-00) and a Go-vs-WASM runtime spike (B-01).

Until the pre-live-credentials gates drills (B-03) pass, development uses synthetic data and test destinations only. No live tenant credentials before that gate.

## Decisions of record

All v1 design decisions were ruled on Dec 3, 2026 (D-01..D-09, S-01..S-03, in `docs/AGENTIC-IPAAS-RULING-SHEET-v1.md`), including:

- Apache-2.0 license (D-09)
- Go as the default compiled target, WASM as the intended runtime form to be settled by the B-01 spike (D-03)
- One standard VM size for v1 — 2 vCPU / 2 GB / 40 GB — not final until the workload-envelope measurement in B-03 (D-06)
- Tenant VMs pull updates; nobody pushes code into a sovereign VM, with a signed security channel (D-05)
- Backups are a guest-encrypted volume under a tenant-held external key; a lost key means backups are unrecoverable, stated plainly (D-08)

## License

Apache-2.0. See [LICENSE](LICENSE).
