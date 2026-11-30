# VictoriousOS AI-resource-aware Fleet extension

This is an optional extension to **protocol major 1, minor 2** (already in use for microphone features). Existing workers continue to function without changes. The VictorLinux coordinator is the only scheduler and the device remains the authority for permissions.

- Device `hello.capabilities.vos_resources` may report the versioned resource object.
- Device `heartbeat.payload.vos_resources` refreshes that snapshot. **If a device previously reported VictoriousOS resources and a later heartbeat or hello omits them, the coordinator marks the report unavailable and blocks new inference placements for that device until a fresh report arrives.** Workers that never supported the extension remain eligible under the legacy checks. This prevents stale RAM budgets being treated as live telemetry.
- The block is validated when present; invalid memory/thermal readings are rejected.
- Jobs whose op begins with `inference.` use `args.estimated_bytes` or `args.min_ai_budget_bytes` as optional nonnegative integer memory requirements. Invalid supplied requirements are rejected during placement, not treated as zero.
- When a worker reports `vos_resources`, its `inference_ready` must be true, its thermal must be allowed, and its reported AI budget must satisfy the job's requirement.
- Existing workers without this extension follow the legacy capability and thermal checks. Non-inference job placement is unchanged.
- Among equally loaded inference workers, prefer a reported budget over unknown, then larger AI budget, then dedicated profile and cooler thermal.

The DroidCommand-AI Android Binder/Fleet integration was merged in PR #373; it emits this optional block when VictoriousOS telemetry is available. The coordinator still cannot prove real-time RAM without a live handset report. Multiple phones do not provide a shared RAM pool.

Run: `python3 -m unittest discover -s fleet/tests -p 'test_vos_resources.py' -v`.
