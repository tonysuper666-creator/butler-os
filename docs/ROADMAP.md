# Butler roadmap

[简体中文](./ROADMAP.zh-CN.md)　[Back to the overview](../README.md)

Status as of 24 December.

<a id="whats-next"></a>

## Six things, and nothing else for now

The backend overhaul comes first. Other directions are paused and will resume from where they stopped.

### 1. Backend overhaul

- **So far:** the new dispatch core handles all dispatching. The old one is switched off, and going back takes one command. The backend has its own project lead. Releases follow a step table.
- **Next:** make every role backed up, so lead agents no longer hand out and chase work; delete the old core and other old code no role uses; then put all contact with the current task platform behind one interface and read machines, paths, accounts and models from configuration. One step at a time, each proven on real work before the next begins.
- **Done when:** the owner says one sentence and, with no lead agent stepping in, the task is written, built, reviewed and delivered; with every task closed and the goal still short, the system opens the next one itself; after a night with all chat windows closed there is a new release, or the ledger says why none was worth it; when one provider runs out, another carries on.

### 2. Panel redesign

- **So far:** new overview and quota pages; the “waiting on you” loop is closed (a question appears, you answer, the answer is recorded in your words and the team carries on); one command deploys the panel and restores the previous version if it comes up unhealthy.
- **Next:** landing and search, removing unused features, smoother conversations, files and settings pages, usage statistics and the iOS app. The old pages go once the new overview has been in steady use.
- **Done when:** one look shows whether all is well, how much is running, whether anything waits on the owner and whether quota will last; quota figures match the providers' pages; it works well on a phone; the live version matches the main branch.

### 3. Machine management

- **So far:** machines are registered with what they can do and how many jobs they take; one that is offline, cannot open its disk or starts nothing is rested and released when it recovers; approved machines are cleared of leftover processes on a schedule, Apple build machines of build output, and spent throwaway simulators have just been added.
- **Next:** set slots from measured processor, memory and disk load, with the hand-set number as the ceiling (queued).
- **Done when:** load is measured; no machine that fits a waiting job sits idle; no job fails because memory or disk filled up; work from a lost machine continues elsewhere; the panel shows how each one is doing.

### 4. Finding and onboarding new models

- **So far:** newly released models are checked for every day; one with a working channel is marked as on trial, and only real work moves it to regular duty.
- **Next:** connect discovery, seat creation, trial and regular duty end to end and prove it on real work. New models are not put to the test before the path is complete.
- **Done when:** a model goes from release to real work without being wired in by hand, and delivery and rework decide whether it becomes a mainstay.

### 5. Finding and tuning new skills

- **So far:** there is an admission rule: pin a revision, run a side-by-side trial under the same conditions, review it independently and count it stable only after several real tasks succeed. A new upstream release does not overwrite the one in use. The daily search for new skills has stopped; research agents look when something is needed. Installed tools and skills are still inventoried every day.
- **Next:** connect this path of discovery and trial to the new core.
- **Done when:** adopted skills show a reviewable improvement on real tasks, those without one stay out and no code of unknown origin is installed.

### 6. Improving existing skills

- **So far:** one comparison gave us writing rules: include only facts a model cannot work out itself; stale content is worse than none, so for things that change, say where to look; test with open questions.
- **Next:** rework the team's existing skills by these rules and remove stale and duplicate material.
- **Done when:** results are the same or better at a cheaper effort level, and the text holds no stale facts.

<a id="a-lead-agent-for-the-whole-team"></a>

## Where it is headed

A general loop that installs on many machines and works with many kinds of model, whichever they are, without becoming bloated commercial software. It should run with only a few weak models and put good ones on the hard parts. In the end it will no longer depend on the current task platform. Installing it on someone else's computer is not required yet, but the groundwork comes first.

The “lead agent” once planned has become a few fixed roles: Butler, project leads and the program. See [Architecture](./ARCHITECTURE.md).
