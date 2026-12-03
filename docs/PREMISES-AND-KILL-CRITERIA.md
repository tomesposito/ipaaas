# ipaaas — Premises and Kill Criteria (project record)

Dec 3, 2026. Drafted during a brief AIPM case exercise that Tom rejected the same morning (the project uses the AIPM loops, not a case — AIPM learning G14). The content was worth keeping; it lives here as project record, not as a case artifact. Status: drafts — Tom has not ruled these as a set; they are the project's own working notes.

## Premises (load-bearing assumptions, with test status)

1. **MCP does not replace the iPaaS runtime.** Protocol vs. runtime: scheduling, retries, credential custody, monitoring, connector upkeep remain. Supported, directional (originating analysis + pattern research).
2. **People want an agent to build their integrations, with the running job model-free.** Untested. Only demand evidence is Tom's own operating experience — a sample of one, and the sample is the builder.
3. **Others will leverage an open source platform, not only use a hosted product.** Untested. Mixed precedent (OpenClaw/Windmill self-host adoption vs. n8n's hosted center of gravity).
4. **One standard VM size fits the workload envelope.** Untested, test defined: the envelope measurement in B-03 settles it; D-06 is not final until measured.
5. **We can build and maintain this with the existing loop.** Supported, directional, for the platform core (patterns already run in production for Tom). Weakest at connector maintenance — hence named maintainers per connector (F19).

## Kill criteria (drafts)

1. **No second operator.** Within 90 days of the reference deployment running the four-workload suite, if no one other than Tom has installed the platform and run a job on their own deployment, the platform premise fails its first test — park as a personal tool, stop calling it a platform.
2. **Envelope failure.** If the envelope measurement shows the standard size cannot run the reference suite with headroom, and no size fixes it at a cost a self-hoster would accept, the one-VM-per-tenant shape is wrong as specified — back to design before building further.
3. **Gates failure.** If any of the seven pre-live-credentials drills cannot pass after two fix rounds, live credentials never ship; if the failing drill is handover or denied-operation, the core trust claim is false — stop, not shrink.
4. **Connector upkeep eats the loop.** Once live jobs exist: if connector drift fixes consume more hands-on time than the jobs save, two months running, the agent-lane economics are wrong — park and record why.
