window.demoProjects = function(en, now) {
    "use strict";
    if (!Number.isFinite(now)) now = Date.now();
    const t = (zh, english) => en ? english : zh;
    const at = minutes => new Date(now + minutes * 6e4).toISOString();
    const day = offset => at(offset * 1440).slice(0, 10);
    const asOf = at(0);
    const project = {
        id: "daybook",
        name: t("拾光", "Daybook"),
        desc: t("四端照片归档工具", "Photo archiving across four platforms"),
        keywords: [ "daybook", t("照片归档", "photo archive") ],
        color: "#92703e",
        order: 1,
        pinned: true,
        archived: false
    };
    const labels = {
        ios: "iOS",
        android: "Android",
        mac: "macOS",
        windows: "Windows",
        shared: t("跨端共用", "Shared")
    };
    const clients = [ "ios", "android", "mac", "windows" ];
    const route = (job, machine, vendor, model, quota, family, provider) => ({
        job: job,
        machine: machine,
        vendor: vendor,
        model: model,
        quota_family: quota,
        model_family: family,
        runtime_provider: provider,
        role_hold: null,
        online: true,
        busy: false,
        doing: [],
        queued: []
    });
    const agents = {
        [t("管家", "Butler")]: route(t("版本协调", "Release lead"), "build-01", "openai", "GPT", "OpenAI", "GPT", "openai"),
        Reed: route(t("移动端验证", "Mobile testing"), "build-02", "google", "Gemini", "Gemini", "Gemini", "gemini"),
        Vale: route(t("桌面端体验", "Desktop design"), "build-03", "codebuddy", "MiniMax M4 · CodeBuddy", "CodeBuddy", "MiniMax", "codebuddy"),
        Iris: route(t("独立复核", "Independent review"), "build-04", "minimax", "MiniMax M4", "MiniMax", "MiniMax", "mcode")
    };
    const issue = (n, end, agent, title, proof, extra = {}) => ({
        id: "DAY-" + n,
        check: "C" + n,
        end: end,
        agent: agent,
        title: title,
        proof: proof,
        covers: [ end ],
        state: "done",
        receipt: "verified",
        ...extra
    });
    const previous = [ issue(15, "shared", "Iris", t("按拍摄月份归档", "Organize photos by capture month"), t("跨月拍摄的照片均归入正确月份。", "Photos taken across a month boundary were filed under the correct month."), {
        covers: clients
    }), issue(16, "shared", "Vale", t("导出相册清单", "Export an album manifest"), t("导出的文件名与原图逐一对应。", "Every exported filename matches its original."), {
        covers: clients
    }) ];
    const active = [ issue(20, "shared", "Iris", t("四端归档后保留原图", "Keep originals intact on all four platforms"), t("120 张样片逐一校验，归档前后文件一致。", "All 120 archived samples match the originals."), {
        covers: clients
    }), issue(21, "shared", "Vale", t("识别改名后重复导入的原图", "Recognize renamed originals on reimport"), t("再次导入同一批样片，新增 0 张。", "Reimporting the same set added no photos.")), issue(22, "ios", "Reed", t("实况照片保留动静配对", "Preserve Live Photo pairs"), t("重新打开相册后，实况照片可正常播放。", "Live Photos play after reopening the album.")), issue(23, "android", "Reed", t("离线导入本地照片", "Import local photos offline"), t("断网导入后可立即打开原图。", "Originals open immediately after an offline import.")), issue(24, "mac", t("管家", "Butler"), t("保留原始拍摄时间", "Preserve capture timestamps"), t("导入前后的拍摄时间和时区一致。", "Capture times and time zones match the source files.")), issue(25, "mac", t("管家", "Butler"), t("外置盘重连后续传", "Resume imports after reconnecting a drive"), t("前 3 轮续传分别用时 3.2、2.6、2.9 秒。第 4 轮测试写入中断，结果待核对。", "The first 3 trials resumed in 3.2, 2.6 and 2.9 seconds. Trial 4 tests a mid-write disconnect. Its result is pending."), {
        state: "running",
        receipt: "observed",
        lane: "agent_qa",
        hold: "agent",
        why: t("外置盘续传已通过 3 / 4 轮", "Drive recovery passed 3 of 4 rounds"),
        action: t("核对最后一轮续传结果", "Check the final recovery run")
    }), issue(26, "android", "Reed", t("省电模式下后台导入", "Import in the background in battery saver mode"), "", {
        state: "evidence",
        receipt: "missing",
        lane: "await_evidence",
        hold: "evidence",
        why: t("缺少省电模式下的长时运行日志", "Missing the extended battery saver log"),
        action: t("补交后台导入日志，核对照片数量", "Attach the background import log and compare photo counts")
    }), issue(27, "windows", "Vale", t("确定同名照片的处理方式", "Decide how to handle duplicate filenames"), t("两张不同的照片可能同名，默认处理方式待确认。", "Different photos can share a filename. The default is undecided."), {
        state: "owner",
        receipt: "blocked",
        lane: "owner",
        hold: "owner",
        why: t("同名时保留两份，还是每次手动选择？", "Keep both copies or ask each time?"),
        action: t("建议默认保留两份，避免覆盖原图", "Keep both by default to avoid overwriting an original")
    }), issue(28, "shared", "Iris", t("比对四端去重结果", "Compare duplicate sets across all four platforms"), "", {
        state: "queued",
        receipt: "missing",
        lane: "agent_qa",
        hold: "agent",
        action: t("用同一批样片核对四端的重复分组", "Compare duplicate groups using the same sample set")
    }) ];
    const planned = [ issue(31, "shared", "Iris", t("为共享相册设置只读权限", "Allow read-only access to shared albums"), "", {
        state: "backlog",
        receipt: "missing",
        lane: "wait_dep",
        hold: "dep",
        why: t("等待 2.0 验收", "Waiting for 2.0 sign-off"),
        action: t("2.0 通过后再排期", "Schedule after 2.0 sign-off")
    }) ];
    function milestone(key, title, after, due, risk, why, cards) {
        const open = cards.filter(c => c.state !== "done");
        const ids = rows => rows.map(c => c.id);
        const groups = {};
        for (const end of [ ...Object.keys(labels), "server", "unknown" ]) {
            const all = cards.filter(c => c.end === end), pending = open.filter(c => c.end === end);
            const checks = cards.filter(c => c.covers.includes(end)).map(c => ({
                id: c.check,
                state: c.receipt,
                ...c.proof ? {
                    ref: c.id
                } : {}
            }));
            const next = pending.map(c => ({
                card: c.id,
                state: c.state,
                reason: c.lane,
                action: c.action
            }));
            groups[end] = {
                total: all.length,
                done: all.length - pending.length,
                open: pending.length,
                open_ids: ids(pending),
                checks: checks,
                verified: checks.filter(c => c.state === "verified").length,
                check_count: checks.length,
                running: ids(pending.filter(c => c.state === "running")),
                backlog_ids: ids(pending.filter(c => c.state === "backlog")),
                waiting_evidence: ids(pending.filter(c => c.state === "evidence")),
                next: next,
                dispatch: "enabled",
                counts: Object.fromEntries(next.map(s => [ s.state, next.filter(x => x.state === s.state).length ])),
                sources: all.length ? {
                    declared: all.length
                } : {}
            };
        }
        const criteria = cards.map(c => ({
            id: c.check,
            text: c.title,
            cards: [ c.id ],
            hold: c.hold,
            state: c.state === "done" ? t("已达成", "met") : c.state === "backlog" ? t("待排期", "Backlog") : c.state === "owner" ? t("待确认", "Awaiting decision") : c.state === "evidence" ? t("待补证据", "Needs evidence") : c.state === "queued" ? t("排队中", "Queued") : t("执行中", "Running"),
            evidence: c.proof ? c.id + " · " + c.proof : ""
        }));
        const gaps = {}, lanes = {};
        for (const c of open) {
            (gaps[c.hold] ||= []).push(c.check);
            lanes[c.lane] = (lanes[c.lane] || 0) + 1;
        }
        return {
            key: key,
            project: project.id,
            name: key + " " + title,
            after: after,
            due: due,
            risk: risk,
            why: why,
            complete: !open.length,
            done: cards.length - open.length,
            total: cards.length,
            criteria: criteria,
            criteria_met: criteria.filter(c => !c.hold).length,
            gate: ids(cards),
            gate_open: ids(open),
            gates_done: !open.length,
            by_platform: true,
            moving: ids(open.filter(c => c.state === "running")),
            gaps: gaps,
            lanes: lanes,
            critical: open.filter(c => c.state !== "backlog").map(c => ({
                id: c.id,
                title: c.title,
                lane: c.lane
            })),
            platform_progress: {
                schema: 1,
                groups: groups,
                excluded_cancelled: 0
            }
        };
    }
    const milestones = [ milestone("1.5", t("按月归档", "Monthly archive"), null, day(-14), "done", t("已发布。四端支持按拍摄月份归档和导出清单。", "Released on all four platforms with monthly folders and manifest export."), previous), milestone("2.0", t("跨端去重", "Cross-platform deduplication"), "1.5", day(5), "at_risk", t("Windows 同名照片处理方式待确认，Android 还缺长时运行日志。", "Windows needs a filename conflict policy. Android still needs an extended run log."), active), milestone("2.1", t("共享相册", "Shared albums"), "2.0", day(35), "later", t("2.0 验收通过后，先验证共享相册的只读权限。", "After 2.0 sign-off, test read-only access to shared albums first."), planned) ];
    const ends = Object.fromEntries(Object.entries(labels).map(([id, name]) => [ id, {
        name: name,
        running: [],
        ready: 0,
        queued: 0,
        main: 0,
        owner: 0,
        dep: 0,
        held: 0,
        closing: 0
    } ]));
    const waits = [], doing = [], campaigns = [], done = [];
    for (const c of [ ...active, ...previous, ...planned ]) {
        const milestone = previous.includes(c) ? "1.5" : planned.includes(c) ? "2.1" : "2.0";
        const seat = agents[c.agent];
        const ref = {
            card: c.id,
            title: c.title,
            milestone: milestone,
            end: c.end,
            project_id: project.id
        };
        const row = {
            id: c.id,
            identifier: c.id,
            projectId: project.id,
            title: c.title,
            milestone: milestone,
            who: {
                name: c.agent,
                role: c.agent,
                model: seat.model
            },
            status: "in_progress"
        };
        if (c.state === "done") {
            done.push({
                ...row,
                status: "done"
            });
        } else if (c.state === "running" || c.state === "queued") {
            const job = {
                ...ref,
                agent: c.agent,
                machine: seat.machine,
                status: c.state,
                source: "dispatch"
            };
            if (c.state === "running") {
                seat.busy = true;
                seat.doing.push(job);
                ends[c.end].running.push({
                    ...ref,
                    agents: [ c.agent ]
                });
                doing.push({
                    ...row,
                    progress: {
                        pct: 75,
                        exact: true,
                        label: c.why
                    }
                });
            } else {
                seat.queued.push(job);
                ends[c.end].queued++;
                campaigns.push({
                    ...row,
                    status: "todo",
                    queued: true,
                    progress: {
                        label: c.action
                    }
                });
            }
        } else if (c.state !== "backlog") {
            if (c.state === "owner") ends[c.end].owner++;
            waits.push({
                ...ref,
                lane: c.lane,
                why: c.why,
                next: c.action
            });
            campaigns.push({
                ...row,
                status: c.state === "owner" ? "blocked" : "in_review",
                progress: {
                    label: c.why
                }
            });
        }
    }
    const machines = Object.values(agents).map(a => ({
        id: a.machine,
        name: a.machine,
        role: a.job,
        agents: 1,
        online: 1,
        working: a.doing,
        wip: 1,
        vendors: [ a.quota_family ]
    }));
    const build_history = clients.map((end, i) => {
        const stages = [ "built", "uploaded", "available" ];
        if (end === "ios") stages.push("experienced", "verified");
        const source = [ "DAY-22", "DAY-23", "DAY-24", "DAY-20" ][i];
        return {
            project: project.name,
            platform: labels[end],
            version: "2.0",
            builds: [ {
                build: 42 - i,
                stages: stages,
                changes: [ t("重复照片预览", "Duplicate preview") ],
                evidence: Object.fromEntries(stages.map(s => [ s, source ])),
                observed_at: Object.fromEntries(stages.map((s, j) => [ s, at(-240 - i * 60 + j * 10) ]))
            } ]
        };
    });
    const system = {
        updated_at: asOf,
        live: {
            dispatch: true,
            plan: false,
            close: false
        },
        total_open: milestones.reduce((n, m) => n + m.total - m.done, 0),
        roadmap: {
            current: "2.0",
            goal: t("四端归档时识别重复照片，保留原图。", "Identify duplicates while preserving originals on all four platforms."),
            milestones: milestones,
            directives: []
        },
        agents: agents,
        machines: machines,
        staffing: {
            registered: 4,
            teams: 2,
            holds: 0,
            missing: 0,
            unbound: 0
        },
        ends: ends,
        waits: waits,
        build_history: build_history,
        batches: {
            owner: [ {
                title: t("同名照片处理方式", "Filename conflict policy"),
                cards: waits.filter(w => w.lane === "owner")
            } ],
            main_session: []
        },
        output: {
            agents: 4,
            online: 4,
            working_now: [ t("管家", "Butler") ],
            h1: {
                started: 6,
                finished: 5,
                dispatched: 7,
                empty_or_failed: 0,
                closed: 5,
                pr_merged: 0,
                criteria_met: 5,
                work_minutes: 56
            }
        },
        quota: {
            fresh: true,
            age_min: 0,
            families: Object.fromEntries(Object.values(agents).map((a, i) => [ a.quota_family, {
                assign_now: true,
                used_pct: [ 46, 32, 24, 18 ][i]
            } ]))
        },
        decisions: [ {
            at: at(-24),
            what: t("开始执行", "Started"),
            card: "DAY-25",
            agent: t("管家", "Butler"),
            machine: "build-01"
        }, {
            at: at(-6),
            what: t("已排队", "Queued"),
            card: "DAY-28",
            agent: "Iris",
            machine: "build-04"
        } ]
    };
    const markdown = t("## 2.0 跨端去重\n\n原图只读。导入前先预览重复分组，同名文件不自动覆盖。\n\n### 样片集\n\n120 张照片，包含 72 张 JPEG、36 张 HEIC 和 12 张 PNG。重复导入未新增照片。外置盘断开后续传单独验收。", "## 2.0 Cross-platform deduplication\n\nOriginals stay read-only. Preview duplicate groups before importing. Never overwrite a photo based on the filename alone.\n\n### Sample set\n\n120 photos, including 72 JPEG, 36 HEIC and 12 PNG files. Reimporting added no copies. Drive recovery is tested separately.");
    const warroom = {
        asOf: asOf,
        system: system,
        githubRadar: {},
        projectDocs: {
            daybook: {
                updatedAt: asOf,
                markdown: markdown
            }
        },
        projectLedger: {
            daybook: {
                decisions: [ {
                    id: "DAY-20",
                    ts: day(-8),
                    rule: t("保留原图，去重前先预览。", "Preserve originals and preview duplicates first.")
                } ],
                events: [ {
                    id: "DAY-21",
                    ts: at(-49).slice(0, 10),
                    slug: "2.0",
                    summary: active[1].proof
                }, {
                    id: "DAY-16",
                    ts: day(-14),
                    slug: "1.5",
                    summary: t("按月归档和清单导出已发布。", "Monthly archives and manifest export released.")
                } ]
            }
        }
    };
    return {
        projects: [ project ],
        allProjects: [ project ],
        warroom: warroom,
        doing: doing,
        campaigns: campaigns,
        done: done,
        targets: [],
        vaultItems: []
    };
};

window.demoConversations = function(en, now) {
    "use strict";
    const t = (zh, english) => en ? english : zh;
    const at = minutes => new Date(now - minutes * 6e4).toISOString();
    const stamp = at(0);
    const project = {
        id: "daybook",
        name: t("拾光", "Daybook"),
        color: "#92703e",
        pinned: true,
        archived: false
    };
    const projects = [ project ];
    const people = [ [ "butler", t("管家", "Butler"), "GPT", "openai", t("版本协调", "Release lead"), t("重复导入修复", "Repeat imports") ], [ "reed", "Reed", "Gemini", "google", t("移动端验证", "Mobile testing"), t("省电模式下的导入", "Battery saver") ], [ "vale", "Vale", "MiniMax M4 · CodeBuddy", "codebuddy", t("桌面端体验", "Desktop design"), t("同名照片怎么存", "Filename conflicts") ], [ "iris", "Iris", "MiniMax M4", "minimax", t("独立复核", "Independent review"), t("四端结果比对", "Cross-platform checks") ] ].map(([key, name, model, vendor, role, sessionTitle], index) => ({
        key: key,
        name: name,
        model: model,
        vendor: vendor,
        role: role,
        sessionTitle: sessionTitle,
        machine: "build-0" + (index + 1)
    }));
    const [butler, reed, vale, iris] = people;
    const who = p => ({
        name: p.name,
        role: p.role,
        model: p.model
    });
    const chart = [ t("| 轮次 | 外置盘重接后恢复用时 |", "| Run | Time to resume after reconnecting |"), "| --- | --- |", "| 1 | 3.2 s |", "| 2 | 2.6 s |", "| 3 | 2.9 s |" ].join("\n");
    const question = t("Windows 遇到同名但内容不同的照片，默认怎么处理？", "What should Windows do when different photos have the same filename?");
    const channels = {};
    const targets = [];
    function channel(p, preview, turns) {
        const messages = turns.map(([minutes, author, text], index) => ({
            id: p.key + "-" + (index + 1),
            from: !author ? "me" : author === p ? "agent" : "peer",
            who: author ? who(author) : null,
            text: text,
            at: at(minutes),
            files: []
        }));
        const last = messages[messages.length - 1];
        const meta = {
            key: p.key,
            name: p.name,
            short: p.name,
            model: p.model,
            desc: p.role,
            machine: p.machine,
            sessionTitle: p.sessionTitle,
            primary: true,
            mode: "demo",
            readonly: false,
            status: "online",
            typing: false,
            executing: false
        };
        channels[p.key] = {
            ...meta,
            messages: messages,
            lastActive: last.at,
            liveStream: null
        };
        targets.push({
            ...meta,
            preview: preview,
            lastAt: last.at,
            lastFrom: last.from,
            lastId: last.id,
            count: messages.length
        });
    }
    channel(butler, t("120 张重导，新增 0 张。续传还差一轮。", "No duplicates in 120 photos. One resume test left."), [ [ 68, null, t("同一批照片从手机导过一次，换到电脑再导，为什么又多了一份？", "I imported these photos from my phone. Why did my computer add them again?") ], [ 59, butler, t("手机把文件名改了，拾光就把它当成了新照片。我改成先比对原图内容。改过名字的原图会跳过，裁剪后的版本会留下。", "The phone renamed the files. Daybook treated each new name as a new photo. I changed the check to compare file contents. Renamed originals are skipped and crops are kept.") ], [ 26, null, t("再试一次，中途拔掉硬盘。接回去以后，已经存好的照片也别重来。", "Try unplugging the drive halfway through. When it reconnects, skip everything already saved.") ], [ 2, butler, [ t("## 重导 120 张，新增 0 张", "## 120 photos reimported, 0 duplicates"), t("把整批照片改名后再导入，图库仍是 **120 张**。逐张核对过，原图内容都没变。", "I renamed the whole batch and imported it again. The library stayed at **120 photos**. Every original still matches its source."), t("macOS 断盘续传已过 **3 / 4 轮**。第 60 张存好后拔盘，接回去都从第 61 张开始。", "The Mac passed **3 of 4** planned trials. Each time I unplugged the drive after photo 60, it resumed at 61."), chart, t("第 4 轮正在测试写入途中断开硬盘，结果待核对。Iris 的四端比对还在排队，将检查是否有残缺或漏存的照片。", "Trial 4 is testing a mid-write disconnect. Its result is pending. Iris is queued to check all four libraries for missing or incomplete photos.") ].join("\n\n") ] ]);
    channel(reed, t("离线导入通过，还缺锁屏后的完整日志。", "Offline passed. Waiting for the screen-off log."), [ [ 48, null, t("手机上还有哪种情况没测完？", "Which mobile case is still open?") ], [ 39, reed, t("iOS 已验证实况照片能配对，照片和短片可以一起回放。Android 断网导入也通过了。", "On iOS, Live Photos keep their motion clip and play back correctly. Android also passed offline import.") ], [ 18, butler, t("Android 开省电模式以后，锁屏半小时再看。记下锁屏前后各存了多少张。", "On Android, turn on battery saver and lock the screen for 30 minutes. Record the counts before and after.") ], [ 9, reed, t("已把检查写进 DAY-26。上次日志在锁屏时就停了，还不能确认后台导入是否继续。\n\n我会核对三处数字：锁屏前已存、解锁后已存、重新打开图库后的总数。", "I added the check to DAY-26. The last log stops when the screen locks, so it can’t tell us whether the import continued.\n\nI’ll compare the count before locking, the count at unlock and the total after reopening the library.") ] ]);
    channel(vale, t("同名的两张照片，建议都保留。", "I’d keep both when the contents differ."), [ [ 41, null, t("两台相机都拍了 IMG_001.jpg，去重会不会把其中一张吞掉？", "Both cameras saved an IMG_001.jpg. Could the duplicate check drop one?") ], [ 32, vale, t("内容不同就会识别为两张。Windows 还需要决定第二张在文件夹里叫什么。", "Different contents mean two distinct photos. Windows still needs a rule for naming the second file.") ], [ 12, vale, [ t("## 我建议默认保留两份", "## I’d keep both by default"), t("原图仍叫 **IMG_001.jpg**，新图另存为 **IMG_001 (2).jpg**。下次再导入这两张会直接跳过。", "Keep **IMG_001.jpg** and save the new photo as **IMG_001 (2).jpg**. Import the same pair again and both are skipped."), t("如果每次都问，整批导入会停下来等人选。DAY-27 等你决定，预览稿已放在成果里。", "Asking every time would pause the batch. DAY-27 is waiting for your choice. The preview is in Files & outcomes.") ].join("\n\n") ] ]);
    channel(iris, t("我会按照片内容比对，不靠文件名和总数。", "I’ll compare contents, not just counts."), [ [ 34, butler, t("四端都显示 120 张，总数一样就算过吗？", "All four libraries show 120 photos. Is the count enough?") ], [ 29, iris, t("还差一步。少了一张又重复一张，总数也能对上。我要把每张原图的校验值和样片清单逐一比对。", "A missing photo and a duplicate would cancel each other out. I’ll match each file against the sample checklist by its checksum.") ], [ 6, iris, [ t("## DAY-28 复核顺序", "## DAY-28 review order"), t("1. 用同一组 72 张 JPEG、36 张 HEIC 和 12 张 PNG 建库。\n2. 改名后重导，核对每张原图只出现一次。\n3. 单独导入一张裁剪版，确认图库变为 121 张。", "1. Start with 72 JPEGs, 36 HEICs and 12 PNGs.\n2. Rename and reimport. Check that each original appears exactly once.\n3. Add one cropped copy. The library should now contain 121 photos."), t("这项复核已排队。样片报告记录的是首轮导入，最终比对会另记结果。", "This review is queued. The sample report covers the first import. I’ll record the final comparison separately.") ].join("\n\n") ] ]);
    function issue(n, person, minutes, title, status) {
        const identifier = "DAY-" + n;
        return {
            id: identifier,
            identifier: identifier,
            project: project.id,
            title: title,
            status: status,
            targetKey: person.key,
            who: who(person),
            machineName: person.machine,
            updatedAt: at(minutes),
            at: at(minutes)
        };
    }
    const done = [ issue(24, butler, 27, t("macOS 保留照片拍摄时间", "Preserve capture dates on macOS"), "done"), issue(23, reed, 38, t("Android 离线导入", "Import offline on Android"), "done"), issue(22, reed, 44, t("iOS 实况照片配对", "Pair Live Photos on iOS"), "done"), issue(21, vale, 49, t("跨端识别改名后的同一张照片", "Recognize renamed originals across devices"), "done"), issue(20, iris, 55, t("四端校验 120 张原图", "Check 120 originals on four platforms"), "done") ];
    const running = {
        ...issue(25, butler, 2, t("macOS 外置盘断开后续传", "Resume after a Mac drive disconnects"), "in_progress"),
        state: "running",
        agentId: butler.key,
        runId: "resume-04",
        since: at(24),
        progress: {
            exact: true,
            pct: 75,
            label: t("已过 3 / 4 轮", "3 of 4 trials passed")
        }
    };
    const review = issue(26, reed, 9, t("Android 省电模式导入，待补长时日志", "Android battery saver needs a longer log"), "in_review");
    const blocked = issue(27, vale, 12, t("Windows 同名照片保留规则", "Windows filename conflict policy"), "blocked");
    const queued = {
        ...issue(28, iris, 6, t("比对四端去重结果", "Compare duplicate checks on four platforms"), "todo"),
        state: "queued",
        queued: true,
        agentId: iris.key,
        runId: "compare-01",
        since: at(6)
    };
    const asks = [ {
        ...blocked,
        example: {
            project: project.name,
            photos: [
                { scene: "coast", label: t("图库中", "In library"), name: "IMG_001.jpg" },
                { scene: "peaks", label: t("待导入", "Incoming"), name: "IMG_001.jpg" }
            ]
        },
        q: question,
        since: blocked.at,
        why: t("建议把新照片存为 IMG_001 (2).jpg，不覆盖原图，也不用中断导入。", "Save the new photo as IMG_001 (2).jpg to keep the original and continue importing."),
        options: [ t("保留两份", "Keep both"), t("每次手动选择", "Ask each time") ],
        recommend: 0
    } ];
    const machines = people.map(p => ({
        id: p.machine,
        name: p.machine,
        status: "online",
        role: p.role,
        note: p.name
    }));
    const quota = {
        asOf: stamp.slice(11, 16) + " UTC",
        rows: people.map((p, i) => ({
            id: "pool-" + p.key,
            name: p.name,
            group: p.model,
            level: "ok",
            used_pct: [ 46, 32, 24, 18 ][i],
            detail: t("本周额度", "Weekly allowance")
        }))
    };
    const days = Array.from({
        length: 7
    }, (_, i) => at((6 - i) * 1440).slice(0, 10));
    const dims = {
        days: days,
        actors: people.map(p => p.name),
        vendors: people.map(p => p.vendor),
        models: people.map(p => ({
            id: p.key,
            label: p.model,
            vendor: p.vendor
        })),
        projects: [ project.id ],
        machines: machines
    };
    const rows = days.flatMap((_, day) => people.map((p, i) => {
        const units = [ 16, 22, 19, 27, 25, 34, 30 ][day] * [ 4, 3, 2, 1 ][i];
        return [ day, i, i, i, 0, i, Math.ceil(units / 3), units * 160, units * 220, units * 80, units * 12, units / 100 ];
    }));
    const sum = (list, field) => list.reduce((n, r) => n + (field ? r[field] : r[7] + r[8] + r[9]), 0);
    const today = rows.filter(r => r[0] === days.length - 1);
    const tokens = {
        asOf: stamp,
        firstDay: days[0],
        lastDay: days[6],
        allTimeDays: days.length,
        allTimeTotal: sum(rows),
        todayTotal: sum(today),
        todayOutput: sum(today, 9),
        todayCacheRead: sum(today, 8),
        weekTotal: sum(rows),
        byPlatform: people.map((p, i) => ({
            key: p.vendor,
            name: p.model,
            tokens: sum([ today[i] ]),
            sharePct: 100 * sum([ today[i] ]) / sum(today)
        })),
        byMachine: people.map((p, i) => ({
            name: p.machine,
            today: sum([ today[i] ]),
            week: sum(rows.filter(r => r[5] === i))
        })),
        github: {
            usedUsd: 6,
            budgetUsd: 30,
            note: t("四端测试构建", "Test builds across four platforms")
        },
        note: t("示例用量，按最近七天的测试记录汇总。", "Sample usage from seven days of testing.")
    };
    const view = {
        at: stamp,
        projects: projects,
        targets: targets,
        chats: [],
        read: Object.fromEntries(targets.map(p => [ "target:" + p.key, p.lastId ])),
        asks: asks,
        doing: [ running ],
        done: done,
        campaigns: [ review, blocked, queued ],
        counts: {
            todo: 1,
            review: 1,
            blocked: 1,
            backlog: 1,
            running: 1,
            done: done.length
        },
        dispatch: {
            enabled: true,
            asOf: stamp
        },
        workMeta: {
            taskCoverage: {
                asOf: stamp,
                checked: 4,
                total: 4
            }
        },
        workStatus: {
            asOf: stamp,
            stale: false,
            review: [ review ],
            blocked: [ blocked ],
            queued: [ queued ],
            idleSeats: []
        },
        health: {
            level: "ok",
            alerts: [],
            quota: quota,
            channels: people.map(p => ({
                name: p.name,
                status: "ok"
            }))
        },
        fleet: {
            asOf: stamp,
            machines: machines
        },
        pendingLogins: [],
        tokens: tokens,
        tokenAnalytics: {
            summary: tokens,
            projects: projects,
            quota: quota,
            analytics: {
                dims: dims,
                rows: rows,
                deliverables: {
                    byProject: {
                        daybook: done.length
                    },
                    byActor: {
                        [butler.name]: 1,
                        Reed: 2,
                        Vale: 1,
                        Iris: 1
                    }
                }
            }
        },
        sharedCoverage: {
            totalChats: channels ? targets.length : 0
        },
        sharedTimeline: targets.map(p => ({
            ts: p.lastAt,
            who: p.name,
            slug: p.sessionTitle,
            text: p.preview
        })).sort((a, b) => a.ts.localeCompare(b.ts))
    };
    const formats = [ [ "JPEG", 72 ], [ "HEIC", 36 ], [ "PNG", 12 ] ];
    const platforms = [ "iOS", "Android", "macOS", "Windows" ];
    const checks = platforms.flatMap(platform => formats.map(([format, n]) => [ platform, format, n, n, 0 ].join(",")));
    const report = [ t("# 拾光 2.0 样片校验报告", "# Daybook 2.0 sample verification"), t("DAY-20 · Iris · 首轮导入", "DAY-20 · Iris · First import"), t("四端各导入同一组 **120 张** 样片。先数文件，再按内容逐张核对原图。四端均无缺失、无改写。", "Each platform imported the same **120 photos**. File counts and individual checksums matched on all four. No originals were missing or modified."), [ t("| 平台 | JPEG | HEIC | PNG | 校验通过 |", "| Platform | JPEG | HEIC | PNG | Matched |"), "| --- | --- | --- | --- | --- |", ...platforms.map(p => "| " + p + " | 72 | 36 | 12 | 120 / 120 |") ].join("\n"), t("这批样片只计 120 张。重复导入、同名冲突和中断续传分开验证，不能由首轮结果推断。", "There are 120 distinct samples. Repeat imports, filename conflicts and interrupted transfers have separate tests.") ].join("\n\n");
    const design = [ t("# 拾光 2.0 去重预览设计稿", "# Daybook 2.0 duplicate preview"), t("DAY-27 · Vale · Windows 待决定", "DAY-27 · Vale · Windows proposal"), t("## 3 张待导入，预计新增 2 张", "## 3 selected, 2 to add"), [ t("| 照片 | 发现 | 建议 |", "| Photo | Finding | Suggested action |"), "| --- | --- | --- |", t("| Bay.jpg | 已有相同内容 | 跳过 |", "| Bay.jpg | Identical file found | Skip |"), t("| IMG_001.jpg | 同名，内容不同 | 存为 IMG_001 (2).jpg |", "| IMG_001.jpg | Name taken, different image | Save as IMG_001 (2).jpg |"), t("| Fern.heic | 新照片 | 按原名保存 |", "| Fern.heic | New photo | Keep name |") ].join("\n"), t("主按钮「导入 2 张」。选择「查看差异」可以并排查看两张同名照片的缩略图、拍摄时间和尺寸，原文件保持不变。", "The main button reads “Import 2 photos”. “Compare” shows both thumbnails, capture times and dimensions side by side. The originals stay untouched.") ].join("\n\n");
    const csv = [ t("平台,格式,样片数,原图一致,缺失", "platform,format,samples,matched,missing"), ...checks ].join("\r\n") + "\r\n";
    function file(id, name, content, person, minutes, pinned) {
        return {
            id: id,
            name: project.name + " 2.0 " + name,
            mime: name.endsWith(".csv") ? "text/csv" : "text/markdown",
            kind: "deliverable",
            project: project.id,
            sourceHost: person.machine,
            pinned: pinned,
            createdAt: at(minutes),
            content: content,
            sizeBytes: encodeURIComponent(content).replace(/%[0-9A-F]{2}/g, ".").length
        };
    }
    const items = [ file("preview-design", t("去重预览设计稿.md", "Duplicate preview.md"), design, vale, 13, true), file("check-report", t("样片校验报告.md", "Sample verification.md"), report, iris, 55, true), file("sample-checks", t("样片校验.csv", "Sample checks.csv"), csv, iris, 56, false) ];
    const pinned = items.filter(f => f.pinned);
    const bytes = list => list.reduce((n, f) => n + f.sizeBytes, 0);
    const vault = {
        items: items,
        policy: {
            maxAgeDays: 30,
            maxSizeMb: 100
        },
        releaseDownloads: [],
        stats: {
            count: items.length,
            totalBytes: bytes(items),
            pinnedCount: pinned.length,
            pinnedBytes: bytes(pinned),
            unpinnedBytes: bytes(items) - bytes(pinned)
        }
    };
    return {
        view: view,
        channels: channels,
        vault: vault
    };
};

(() => {
    "use strict";
    const lang = new URLSearchParams(window.location.search).get("lang");
    const en = window.demoEnglish = !/^zh(?:-cn)?$/i.test(lang);
    const t = (zh, english) => en ? english : zh;
    const memory = new Map;
    window.demoStorage = {
        get length() {
            return memory.size;
        },
        key(index) {
            return Array.from(memory.keys())[Number(index) >>> 0] ?? null;
        },
        getItem(key) {
            return memory.get(String(key)) ?? null;
        },
        setItem(key, value) {
            memory.set(String(key), String(value));
        },
        removeItem(key) {
            memory.delete(String(key));
        },
        clear() {
            memory.clear();
        }
    };
    window.demoNavigation = (state, setLayout, languageLink) => {
        const pages = new Set([ "workspace", "warroom", "outcomes", "cockpit" ]);
        if (!window.location.hash) window.history.replaceState(null, "", "#cockpit");
        const route = () => {
            const name = window.location.hash.slice(1);
            if (name === "project-daybook") return "warroom";
            return pages.has(name) ? name : "workspace";
        };
        const restore = () => {
            const page = route();
            const daybook = window.location.hash === "#project-daybook" && state.warroom.activeProject !== "daybook";
            if (daybook) state.warroom.activeProject = "daybook";
            languageLink.hash = page;
            if (state.layout !== page || daybook) setLayout(page);
        };
        window.addEventListener("butler:layout", () => {
            const page = state.layout;
            if (!pages.has(page)) return;
            languageLink.hash = page;
            if (page !== route()) window.history.pushState(null, "", "#" + page);
        });
        window.addEventListener("popstate", restore);
        window.addEventListener("hashchange", restore);
        restore();
    };
    const unavailable = t("此操作不在演示范围内。", "This action is unavailable in the demo.");
    const json = (data, status = 200) => new Response(JSON.stringify(data), {
        status: status,
        headers: {
            "Content-Type": "application/json; charset=utf-8"
        }
    });
    const reject = (status = 404) => json({
        ok: false,
        error: unavailable
    }, status);
    window.fetch = async () => reject();
    window.XMLHttpRequest = window.WebSocket = window.EventSource = class {
        constructor() {
            throw new Error(unavailable);
        }
    };
    const now = Date.now();
    const {view: view, channels: channels, vault: vault} = window.demoConversations(en, now);
    const board = window.demoProjects(en, now);
    board.targets = view.targets;
    board.vaultItems = vault.items;
    view.projects = board.projects;
    view.vaultStats = vault.stats;
    const streams = new Set;
    window.EventSource = class extends EventTarget {
        static CONNECTING=0;
        static OPEN=1;
        static CLOSED=2;
        readyState=0;
        constructor(url) {
            super();
            if (url !== "/api/events") throw new Error(unavailable);
            this.url = url;
            streams.add(this);
            queueMicrotask(() => {
                if (!streams.has(this)) return;
                this.readyState = 1;
                const open = new Event("open");
                this.dispatchEvent(open);
                this.onopen?.(open);
                this.send("hello", {
                    pendingLogins: [],
                    read: view.read
                });
            });
        }
        send(type, data) {
            if (this.readyState === 1) this.dispatchEvent(new MessageEvent(type, {
                data: JSON.stringify(data)
            }));
        }
        close() {
            streams.delete(this);
            this.readyState = 2;
        }
    };
    function emit(type, data) {
        for (const client of streams) queueMicrotask(() => client.send(type, data));
    }
    const replies = {
        butler: t("DAY-25 · 改名后重导 120 张，新增 0 张。断盘续传已过 3 轮，都从第 61 张继续。还要核对写入中途断开的那一轮。", "DAY-25 · Reimporting 120 renamed photos added no copies. Three recovery tests resumed at photo 61. The mid-write interruption still needs checking."),
        reed: t("DAY-26 · Android 离线导入已通过。省电模式还缺锁屏 30 分钟的日志，要比对锁屏前、解锁后和重开图库时的照片数量。", "DAY-26 · Android passed offline import. Battery saver still needs a 30-minute screen-off log. Compare counts before locking, at unlock and after reopening the library."),
        vale: t("DAY-27 · 两张不同的照片都叫 IMG_001.jpg。保留两份会把新图存为 IMG_001 (2).jpg，每次手动选择则会暂停导入。打开『当前工作』，在『待我决定』里选择。", "DAY-27 · Two different photos are named IMG_001.jpg. Keeping both saves the second as IMG_001 (2).jpg. Asking each time pauses the import. Choose a rule under Needs your decision in Current work."),
        iris: t("DAY-28 · 四端比对还在排队。先逐张核对 72 张 JPEG、36 张 HEIC 和 12 张 PNG。重导后应仍为 120 张，加一张裁剪版才应变成 121 张。", "DAY-28 · The comparison is queued. Check 72 JPEGs, 36 HEICs and 12 PNGs on each platform. Expect 120 after reimporting and 121 after adding one crop.")
    };
    let sequence = 0;
    function respond(key, question) {
        const channel = channels[key];
        const target = view.targets.find(row => row.key === key);
        const at = view.at = channel.lastActive = (new Date).toISOString();
        const message = (from, who, text) => ({
            id: "demo-" + ++sequence,
            from: from,
            who: who,
            text: text,
            at: at,
            files: []
        });
        const who = {
            name: target.name,
            role: target.desc,
            model: target.model
        };
        const label = t("本地演示回执 · 未调用模型", "Demo reply · No model was called.");
        if (question) channel.messages.push(message("me", null, question));
        const reply = message("agent", who, label + "\n\n" + replies[key]);
        channel.messages.push(reply);
        Object.assign(target, {
            lastAt: at,
            lastId: reply.id,
            lastFrom: "agent",
            count: channel.messages.length,
            preview: replies[key]
        });
        view.sharedTimeline.push({
            ts: at,
            who: target.name,
            slug: target.sessionTitle,
            text: replies[key]
        });
        emit("chat", {
            channels: {
                [key]: channel
            }
        });
        emit("view", {
            view: view
        });
        return json({
            ok: true,
            delivery: "demo",
            channel: channel
        });
    }
    function decide({choice: choice = "", text: text = ""}) {
        const ask = view.asks.find(row => row.id === "DAY-27");
        if (!ask) return reject(409);
        if (typeof text !== "string" || text.length > 4e3 || (choice === "" ? !text.trim() : !ask.options.includes(choice))) return reject(400);
        const rule = choice || t("自定义说明", "Custom instructions");
        const why = t("本页选择「" + rule + "」，还缺 Windows 测试结果。", "Local choice: “" + rule + "”. The Windows test result is still missing.");
        const title = t("验证 Windows 同名照片的处理方式", "Test the Windows filename conflict rule");
        const next = t("用两张同名照片测试并核对原图", "Test two photos with the same name and check both originals");
        const id = ask.id;
        const status = view.workStatus;
        const item = status.blocked.find(row => row.id === id);
        const update = {
            title: title,
            status: "in_review",
            progress: {
                label: why
            },
            updatedAt: (new Date).toISOString()
        };
        Object.assign(item, update);
        Object.assign(view.campaigns.find(row => row.id === id), update);
        Object.assign(board.campaigns.find(row => row.id === id), update);
        status.blocked = status.blocked.filter(row => row.id !== id);
        status.review.push(item);
        view.counts.blocked--;
        view.counts.review++;
        view.asks = view.asks.filter(row => row.id !== id);
        view.decision = { rule, photos: ask.example.photos };
        const system = board.warroom.system;
        const stage = system.roadmap.milestones.find(row => row.key === "2.0");
        const windows = stage.platform_progress.groups.windows;
        const lane = "await_evidence";
        Object.assign(system.waits.find(row => row.card === id), {
            title: title,
            lane: lane,
            why: why,
            next: next
        });
        system.batches.owner = [];
        system.ends.windows.owner = 0;
        stage.why = why + t("Android 还缺长时运行日志。", " Android still needs an extended run log.");
        Object.assign(stage.critical.find(row => row.id === id), {
            title: title,
            lane: lane
        });
        Object.assign(stage.criteria.find(row => row.id === "C27"), {
            text: title,
            state: t("待补证据", "Needs evidence"),
            hold: "evidence",
            evidence: ""
        });
        delete stage.gaps.owner;
        delete stage.lanes.owner;
        stage.gaps.evidence.push("C27");
        stage.lanes[lane]++;
        windows.checks.find(row => row.id === "C27").state = "missing";
        Object.assign(windows.next.find(row => row.card === id), {
            state: "evidence",
            reason: lane,
            action: next
        });
        windows.waiting_evidence.push(id);
        windows.counts = {
            evidence: 1
        };
        board.warroom.projectLedger.daybook.decisions.unshift({
            id: id,
            ts: update.updatedAt.slice(0, 10),
            rule: why
        });
        replies.vale = "DAY-27 · " + why + " " + next + t("。", ".");
        return respond("vale", [ choice, text.trim() ].filter(Boolean).join("\n"));
    }
    function read(path) {
        switch (path) {
          case "/api/view":
            return json(view);

          case "/api/channels":
          case "/api/channels?fresh=1":
            return json({
                channels: channels,
                at: view.at
            });

          case "/api/warroom":
            return json(board);

          case "/api/token-analytics":
            return json(view.tokenAnalytics);

          case "/api/vault":
            return json(vault);

          case "/api/progress-brief":
            return json({
                at: view.at,
                sections: view.targets.map(target => ({
                    label: target.name,
                    items: [ replies[target.key] ]
                }))
            });

          case "/api/shared-digest":
            return json({
                coverage: view.sharedCoverage,
                digest: {
                    asOf: view.at,
                    markdown: Object.values(replies).join("\n\n"),
                    mainlineCount: 1,
                    hostsOnline: view.fleet.machines.map(machine => machine.name)
                }
            });
        }
        const target = view.targets.find(row => path === "/api/targets/" + row.key || path === "/api/targets/" + row.key + "?fresh=1");
        if (target) return json(channels[target.key]);
        const file = vault.items.find(row => path === "/api/vault/file/" + row.id || path === "/api/vault/file/" + row.id + "?dl=1");
        if (file) return new Response(file.content, {
            headers: {
                "Content-Type": file.mime + "; charset=utf-8"
            }
        });
        return reject();
    }
    window.fetch = async (path, options = {}) => {
        if (typeof path !== "string") return reject();
        const method = String(options.method || "GET").toUpperCase();
        if (method === "GET" && options.body == null) return read(path);
        if (method !== "POST") return reject(405);
        const target = view.targets.find(row => path === "/api/targets/" + row.key + "/messages");
        if (!target && path !== "/api/read" && path !== "/api/asks/DAY-27") return reject();
        if (typeof options.body !== "string") return reject(400);
        let body;
        try {
            body = JSON.parse(options.body);
        } catch {
            return reject(400);
        }
        if (!body || typeof body !== "object" || Array.isArray(body)) return reject(400);
        const only = (...keys) => Object.keys(body).every(key => keys.includes(key));
        if (path === "/api/read") {
            const row = view.targets.find(item => "target:" + item.key === body.key);
            if (!only("key", "lastId") || !row || !channels[row.key].messages.some(msg => msg.id === body.lastId)) return reject(400);
            view.read[body.key] = body.lastId;
            emit("read", view.read);
            return json({
                ok: true,
                read: view.read
            });
        }
        if (path === "/api/asks/DAY-27") return only("choice", "text") ? decide(body) : reject(400);
        const {text: text, files: files = [], forwardToButler: forwardToButler = false, deliveryMode: deliveryMode = "queue"} = body;
        if (!only("text", "files", "forwardToButler", "deliveryMode") || typeof text !== "string" || !text.trim() || !Array.isArray(files) || files.length || forwardToButler !== false || deliveryMode !== "queue") return reject(400);
        return respond(target.key, text.trim());
    };
})();
