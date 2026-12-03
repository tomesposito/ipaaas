# B-02 acceptance evidence

On December 3, 2026, `python3 tenant/acceptance.py` exited 0 against implementation commit `fd00f41` on Linux, using Go 1.23.4 and Node 24.22.1. The drill submitted forms through the loopback HTTP UI and observed the registry and recording destinations independently. All credentials, records and services were synthetic.

| Check | Observed result |
| --- | --- |
| J1–J6 and first use | Chat created the plan. Keys required host confirmation. First-use approval unlocked the build. Replaying that approval returned HTTP 409. The test card showed sample output and counts. Preview left the destination empty. Pin approval registered the tested version. |
| Scheduled execution | With the author offline, a one-second schedule completed in 0.079 s with zero model cost. Four fetched, two accepted, one rejected, one duplicate, two committed. The author wake counter stayed at one. |
| Forced schema drift | Renaming the source field to `email_address` paused manifest `e00b150f10d9`. The exception author tested the failed batch and a separately defined regression fixture that checked which duplicate survived. Approval promoted `4b989b8c42df`, which then ran successfully. Rejection on a restored copy kept the original hash paused. |
| Vault and egress | The fixture verified the substituted authorization header. The generated credentials were absent from all three screens and persisted cards. The broker denied a non-allowlisted host and a reference issued for a different execution identity. |
| Unknown completeness | The source reported five expected rows and returned four, including a newer record. The registry watermark stayed at 2026-01-03. Chat and Jobs both showed the discrepancy. |
| Fencing and watchdog | A restored tenant with overdue work recorded zero new runs while inhibited. Activation failed while the original held the lock. After fencing and validation the copy dispatched. Killing its scheduler caused the watchdog to replace the process and a later occurrence completed. Corrupted artifact bytes failed validation. Removing the registry file failed closed. |

The drill used separate local processes and restored directories with a shared fence authority. It exercised process death and recovery without rebooting a VM. The supplied systemd unit was not installed during the drill.
