# Butler design decisions

[简体中文](DESIGN-DECISIONS.zh-CN.md)

When several AI agents work at once, can the user still tell who owns each task, which build to try and which decisions still apply? These examples explain Butler’s design choices. See [Five changes to Butler’s backend](FIVE-CHANGES.md) for what has been tested.

**Scope** This guide covers features of my private Butler deployment. The public repository contains only part of the implementation.

## 01 Coordination and handoffs

**Why keep separate conversations if one coordinator can take every request?**

Interleaving several tasks makes earlier decisions hard to find. A quick question can stay in the current conversation. A follow-up belongs with the original task. An explicit new assignment starts as a draft so the user can check its content and owner. Quotes, secondhand reports and ordinary discussion should never start work on their own. Users can talk directly to the agent responsible.

**How much work should the coordinator do?**

It interprets requests, assigns work, checks results and follows up on commitments. Other agents handle lengthy execution. Existing processes can collect status and produce routine statistics. A user may authorize proactive research while limiting a particular discussion to evaluation.

**How can another model take over?**

Keep the goal, latest instructions, confirmed actions, uncertainties and next step with the task. After a cancellation request, confirm that the previous run has ended. When a submission or release has an uncertain outcome, check the original request before retrying.

**Which model makes the best coordinator?**

That remains open. Replay the same completed tasks without showing later outcomes. Compare how well candidates route follow-ups, respect revised decisions, investigate conflicting reports and avoid duplicate work after a handoff. Measure time to the first useful response and actual resource use as well.

## 02 Product ownership

**Does every project need a permanent lead?**

When the team focuses on one product, Butler owns its overall outcome. Work can run in parallel within that product. Save ideas for others until the focus shifts. Revisit permanent leads if multiple products need sustained development at the same time.

**Should research continue after the user chooses a direction?**

Yes. Investigate alternatives while progressing with agreed work. If new evidence challenges a decision, explain its implications and recommend a way forward. The user decides whether to change the product’s direction.

**How should a shared feature count toward progress?**

Suppose mobile and desktop clients both export documents. If the goal is to open each other’s files, a screenshot from one client is insufficient. Both clients can show the result, but it counts once overall. A corrected verdict should also update dependent milestones.

## 03 Unattended work and releases

**Should a roadmap specify every build?**

The user defines the intended experience for a major release. Butler sequences builds, tests and fixes within the scope of the user’s authorization. A later build can correct a reversible local change. If one test needs unavailable equipment or permissions, independent work can continue.

**What progress should a returning user see?**

Start with the last version they tried. Explain what improved, which claims have evidence, what they can try now and where their judgment is needed. Fixing a single blocker can be worth more than shipping several builds. When the task list is empty, revisit the release goals.

**Does restoring a backup make a replacement ready to take over?**

Open the backup in isolation. Check task records, handoff state and unconfirmed requests. Reconcile changes since the backup and verify that the original dispatcher has stopped. Otherwise both dispatchers could issue the same assignment.

## 04 Resource allocation

**Should the team create extra tasks to use an expiring allowance?**

Prioritize quality and delivery time. When outcomes are comparable, prefer resources with spare capacity. Include execution time, rework and delays to other tasks in the comparison. Unused capacity is acceptable.

**How can users keep chatting while background work continues?**

Reduce background assignments when usage outpaces the cycle, then restore their priority as consumption slows. A separate reserve aims to keep at least one capable conversation channel available.

**Who can release that reserve?**

Pools with reserve protection pause ordinary new assignments when they reach their thresholds. Users can keep chatting within service limits or authorize background use of a selected pool’s reserve for the current cycle. The scheduler checks permission before dispatch. Revocation, expiry, exhaustion and independent pauses can block new work. Active runs require separate handling.

## 05 Learning and information quality

**How much can a single comment teach the system?**

A user may find a screen harsh because of contrast, visual hierarchy or the viewing environment. Record the basis for an inference, where it applies and any counterexamples. Distinguish explicit instructions, temporary decisions and inferences. One comment is insufficient grounds to default every project to dark mode.

**Should an incorrect report trigger a model change?**

Locate the error first. Imagine a test report ends with a failure but the summary says every test passed. Check the original report, the passages the model received, its response and the stored summary. A different model cannot read a missing paragraph.

Readers and coordinators can both flag problems. Once the input is complete, test changes to the prompt, reasoning effort or model separately. Retest known failures alongside cases that were previously correct.
