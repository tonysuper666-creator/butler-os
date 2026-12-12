# Five changes to Butler’s backend

[简体中文](FIVE-CHANGES.zh-CN.md)

Butler coordinates AI agents working on the same product. Imagine an export test fails and a new agent takes over. Can an earlier passing result count? If the desktop fix works, can the whole release ship? This fictional example illustrates five changes. See [Design decisions](DESIGN-DECISIONS.md) for the reasoning behind them.

**Scope** I made and tested these changes in my private Butler deployment. The public repository contains only part of the implementation.

The checks below cover specific backend behaviors through sampled records, simulations and isolated restores. The user interface, production releases and prolonged unattended operation each need separate validation.

## 01 Coordination and handoffs

**Who checks the previous test result after a handoff?**

The incoming agent gets the goal, execution status and unresolved questions. It must match the task, run and owner. A successful assignment establishes who received the task. The result needs a separate check. The previous agent may still be working after the platform acknowledges a cancellation request.

- **Verified** Sampled assignments showed that the same request could reuse its original receipt. After a simulated interruption, the incoming agent could look up the request without creating another task. A previous run’s passing result could not prove completion of the current run. After a cancellation request, reassignment waits for the previous run to end.
- **Open** Test a live handoff between coordinators from different providers. Check for lost constraints, duplicate actions and questions the user has already answered.

## 02 Product focus and progress across platforms

**Does a successful desktop export satisfy the release goal?**

First match the project and release. Then separate platform requirements from shared ones. To claim that two clients can exchange files, test each client opening the other’s export.

- **Verified** Progress records separate projects, releases and clients. A shared acceptance criterion counts once in the overall total. In a simulation, withdrawing a pass reduced the total and put the dependent release back on hold. The scheduler rechecks prerequisites before dispatch. When a simulated read failed, it declined to rely on the earlier pass.
- **Open** Switch focus after a full product release meets its criteria. Confirm that earlier tasks remain traceable and new work stays within the new project’s scope.

## 03 Delivery and recovery

**Can users try the fix as soon as the upload finishes?**

Building, uploading, download availability, independent verification and user trials are separate events. The recipient checks the actual file. If a submission has an uncertain outcome, look up the original request first.

- **Verified** Historical records distinguish uploads, availability and user trials. Transferred files with mismatched checksums failed verification. An isolated restore recovered task and handoff records without starting the dispatcher.
- **Open** Exercise sustained delivery with real builds, retrieve and restore backups across a day boundary, and test a live failover. Reconcile changes made since the backup before allowing a replacement to dispatch work.

## 04 Resource allocation

**Can background tests use up the capacity reserved for conversation?**

The scheduler assigns less background work when usage grows too quickly. Pools with reserve protection pause ordinary new assignments when they reach their thresholds. Users can still chat within the provider’s limits. Permission to use the reserve applies only to the selected pool for the current cycle.

- **Verified** Read-only checks compared scheduling conditions against recorded state. Simulations confirmed that revocation, a cycle reset or a separate pause invalidated earlier clearance at the final check. State can still change between that check and dispatch. Tests of the configuration comparison also excluded planned runs without execution records.
- **Open** Observe a real quota reset. Compare model configurations on comparable tasks using first-pass acceptance, rework, usage and elapsed time. Keep missing usage marked unknown.

## 05 Memory and corrections

**Will an inaccurate test summary keep affecting later decisions?**

Trace the error through the source, the input the model received, its response and the saved summary. Apply standing rules and temporary decisions within their respective scopes. Editing the search index leaves the underlying decision intact.

- **Verified** Checks on sampled decisions compared source records, diagnostics and summary copies. Missing diagnostics leave the check result unknown and the original decision’s status unchanged. Tests with simulated daily backups detected duplicate active decisions from the same source and previously quarantined automated notices becoming active again. Corrections appeared in the later observation. The checks skipped comparisons across missing days and counted entries with unknown truncation status separately.
- **Open** These checks identify structural problems in records. Evaluating how well a model understands intent requires tracking recurring errors over time and retesting previously correct cases. Check that temporary decisions expire and project preferences stay local.
