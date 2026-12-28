"use strict";

const outcomesView = {
    kind: "全部",
    query: "",
    project: "",
    tab: "overview",
    limit: 20,
    version: 0,
    refresh: null
};

const outcomeLabels = {
    "全部": "All",
    "安装包": "Installers",
    "文档与报告": "Documents & reports",
    "设计与媒体": "Design & media",
    "数据": "Data",
    "其他文件": "Other files"
};

function outcomeKind(name, mime = "") {
    mime = String(mime || "");
    const ext = String(name || "").toLowerCase().split(".").pop();
    if ([ "ipa", "apk", "aab", "exe", "msi", "msix", "appinstaller", "pkg", "dmg", "deb", "rpm" ].includes(ext)) return "安装包";
    if (/^(image|video|audio)\//.test(mime) || [ "sketch", "fig", "psd", "svg", "png", "jpg", "jpeg", "webp", "heic", "mov", "mp4" ].includes(ext)) return "设计与媒体";
    if ([ "csv", "tsv", "json", "jsonl", "xlsx", "xls", "parquet", "sqlite" ].includes(ext)) return "数据";
    if (mime.startsWith("text/") || [ "log", "md", "txt", "pdf", "rtf", "doc", "docx", "pages", "pptx", "key", "html" ].includes(ext)) return "文档与报告";
    return "其他文件";
}

function loadOutcomeCatalog() {
    return {};
}

function outcomeItems(items, catalog = {}, releaseDownloads) {
    const files = items.map(f => {
        const o = catalog.overrides?.[f.id] || {};
        return {
            ...f,
            project: o.project || f.project || "other",
            label: o.label || f.name,
            featured: f.pinned || f.id === "sample-checks",
            category: o.kind || outcomeKind(f.name, f.mime)
        };
    });
    return files.sort((a, b) => (Date.parse(b.createdAt) || 0) - (Date.parse(a.createdAt) || 0));
}

function outcomeGroups(items) {
    const groups = new Map;
    for (const f of items) {
        if (!groups.has(f.project)) groups.set(f.project, []);
        groups.get(f.project).push(f);
    }
    return [ ...groups.entries() ].sort(([a], [b]) => a === "daybook" ? -1 : b === "daybook" ? 1 : a === "other" ? 1 : b === "other" ? -1 : a.localeCompare(b));
}

function outcomeOverview(items) {
    return outcomeGroups(items).map(([project, rows]) => ({
        project: project,
        total: rows.length,
        documents: rows.filter(f => f.featured || f.pinned === true || /\.pdf$/i.test(f.name)).sort((a, b) => Number(b.pinned === true) - Number(a.pinned === true) || Number(b.featured) - Number(a.featured)).slice(0, 4),
        installers: rows.filter(f => f.category === "安装包").slice(0, 4),
        installerCount: rows.filter(f => f.category === "安装包").length
    }));
}

async function renderOutcomesPage() {
    const stage = document.getElementById("outcomes-stage");
    if (!stage) return;
    const english = document.documentElement.lang === "en";
    const t = (zh, en) => english ? en : zh;
    const ticket = ++outcomesView.version;
    outcomesView.refresh = null;
    const searchLabel = t("搜索文件或项目", "Search files or projects");
    const filter = el("input", {
        type: "search",
        class: "wb-filter",
        placeholder: searchLabel,
        "aria-label": searchLabel,
        value: outcomesView.query
    });
    const list = el("div", {
        class: "out-list priv-mask",
        "aria-live": "polite"
    });
    const switches = el("div", {
        class: "out-tabs",
        "aria-label": "成果视图"
    });
    const controls = el("div", {
        class: "out-tools"
    });
    const kind = el("select", {
        class: "wb-filter",
        "aria-label": t("文件类型", "File type")
    });
    const projectFilter = el("select", {
        class: "wb-filter",
        "aria-label": t("项目", "Project")
    });
    for (const category of [ "全部", "文档与报告", "设计与媒体", "数据", "其他文件" ]) {
        kind.append(el("option", {
            value: category,
            selected: outcomesView.kind === category
        }, category === "全部" ? t("全部类型", "All types") : t(category, outcomeLabels[category])));
    }
    for (const [id, name] of [ [ "overview", t("常用", "Overview") ], [ "files", t("全部文件", "All files") ], [ "history", t("交付记录", "Delivery history") ] ]) {
        const button = el("button", {
            type: "button",
            "aria-pressed": String(id === outcomesView.tab),
            onclick: () => {
                if (id !== outcomesView.tab) {
                    outcomesView.tab = id;
                    outcomesView.limit = 20;
                    void renderOutcomesPage();
                }
            }
        }, name);
        switches.append(button);
    }
    if (outcomesView.tab === "files") controls.append(filter, projectFilter, kind);
    stage.replaceChildren(el("div", {
        class: "out-page"
    }, el("header", {
        class: "out-heading"
    }, el("h1", {}, t("文件与成果", "Files & outcomes"))), el("div", {
        class: "out-bar"
    }, switches, controls), list));
    list.append(el("p", {
        class: "out-empty"
    }, t("正在读取…", "Loading…")));
    try {
        if (outcomesView.tab !== "history") {
            const [initial, catalog] = await Promise.all([ api("/api/vault"), loadOutcomeCatalog() ]);
            let {data: data} = initial;
            if (ticket !== outcomesView.version) return;
            if (!Array.isArray(data?.items)) throw Error("未收到文件列表。");
            state.vault.data = data;
            const projects = getProjectMetaMap();
            const projectName = id => id === "other" ? t("未归类", "Unsorted") : projects.get(id)?.name || id;
            const go = (project = "", type = "全部") => {
                outcomesView.tab = "files";
                outcomesView.project = project;
                outcomesView.kind = type;
                outcomesView.query = "";
                outcomesView.limit = 20;
                void renderOutcomesPage();
            };
            const row = f => {
                const ext = f.name?.match(/\.([a-z0-9]{1,8})$/i)?.[1]?.toUpperCase() || "FILE";
                const meta = [ t(f.category, outcomeLabels[f.category]), f.sizeBytes == null ? "" : fmtBytes(f.sizeBytes), f.createdAt && Number.isFinite(Date.parse(f.createdAt)) ? new Date(f.createdAt).toLocaleDateString(english ? "en-GB" : "zh-CN") : "" ].filter(Boolean).join(" · ");
                const view = el("button", {
                    type: "button",
                    class: "out-name",
                    onclick: () => previewVaultItem({
                        ...f,
                        preferArchived: true
                    })
                }, f.label);
                return el("article", {
                    class: "out-row"
                }, el("span", {
                    class: "out-file-mark",
                    "aria-hidden": "true",
                    "data-kind": f.category
                }, ext), el("div", {
                    class: "out-row-copy"
                }, view, el("small", {}, meta)), el("button", {
                    type: "button",
                    class: "out-action wb-action",
                    onclick: () => previewVaultItem(f)
                }, t("预览", "Preview")));
            };
            function draw() {
                const all = outcomeItems(data.items, catalog, data.releaseDownloads);
                const groups = outcomeGroups(all);
                const projectIds = [ ...new Set([ ...groups.map(([id]) => id), ...outcomesView.project ? [ outcomesView.project ] : [] ]) ];
                projectFilter.replaceChildren(el("option", {
                    value: ""
                }, t("全部项目", "All projects")), ...projectIds.map(id => el("option", {
                    value: id
                }, projectName(id))));
                projectFilter.value = outcomesView.project;
                list.replaceChildren();
                if (outcomesView.tab === "overview") {
                    list.append(el("div", {
                        class: "out-overview-head"
                    }, el("p", {}, outcomesView.project ? projectName(outcomesView.project) : t("按项目查看设计稿、报告和样例数据。", "Designs, reports and sample data by project.")), el("button", {
                        class: "out-action wb-action",
                        type: "button",
                        onclick: () => go(outcomesView.project)
                    }, t(`全部归档（${outcomesView.project ? all.filter(f => f.project === outcomesView.project).length : all.length}）`, `All files (${outcomesView.project ? all.filter(f => f.project === outcomesView.project).length : all.length})`)), outcomesView.project ? el("button", {
                        class: "out-action wb-action",
                        type: "button",
                        onclick: () => {
                            outcomesView.project = "";
                            void renderOutcomesPage();
                        }
                    }, t("所有项目", "All projects")) : null));
                    if (!Array.isArray(data.releaseDownloads) && !catalog.asOf) list.append(el("p", {
                        class: "out-empty"
                    }, t("发布安装包目录暂不可用。", "Release inventory is unavailable.")));
                    const scoped = outcomesView.project ? all.filter(f => f.project === outcomesView.project) : all;
                    const overview = outcomeOverview(scoped);
                    for (const g of overview) {
                        if (!g.documents.length && !g.installers.length) continue;
                        const box = el("section", {
                            class: "out-project wb-surface"
                        }, el("div", {
                            class: "out-project-head"
                        }, el("h2", {}, projectName(g.project)), el("button", {
                            type: "button",
                            class: "out-action wb-action",
                            onclick: () => go(g.project)
                        }, t(`全部 ${g.total} 份`, `All ${g.total} files`))));
                        if (g.documents.length) box.append(el("div", {
                            class: "out-subhead"
                        }, t("设计稿与文档", "Designs & documents")), ...g.documents.map(row));
                        list.append(box);
                    }
                    const quieter = overview.filter(g => !g.documents.length && !g.installers.length);
                    if (quieter.length) list.append(el("div", {
                        class: "out-other-projects"
                    }, el("h2", {}, t("其他归档", "Other archives")), ...quieter.map(g => el("button", {
                        type: "button",
                        class: "out-action wb-action",
                        onclick: () => go(g.project)
                    }, `${projectName(g.project)} · ${g.total}`))));
                    if (!scoped.length) list.append(el("p", {
                        class: "out-empty"
                    }, t("暂无归档文件。", "No archived files.")));
                    return;
                }
                const filtered = all.filter(f => (!outcomesView.project || f.project === outcomesView.project) && (outcomesView.kind === "全部" || f.category === outcomesView.kind) && [ f.name, f.label, projectName(f.project) ].join(" ").toLocaleLowerCase().includes(outcomesView.query.toLocaleLowerCase()));
                list.append(el("p", {
                    class: "out-count"
                }, t(`找到 ${filtered.length} 份文件`, `${filtered.length} files`)));
                for (const [id, files] of outcomeGroups(filtered.slice(0, outcomesView.limit))) list.append(el("section", {
                    class: "out-project wb-surface"
                }, el("div", {
                    class: "out-project-head"
                }, el("h2", {}, projectName(id)), el("small", {}, String(filtered.filter(f => f.project === id).length))), ...files.map(row)));
                if (filtered.length > outcomesView.limit) list.append(el("button", {
                    type: "button",
                    class: "out-action wb-action",
                    onclick: () => {
                        outcomesView.limit += 20;
                        draw();
                    }
                }, t(`查看更多（剩余 ${filtered.length - outcomesView.limit}）`, `Show more (${filtered.length - outcomesView.limit} remaining)`)));
                if (!filtered.length) list.append(el("p", {
                    class: "out-empty"
                }, t("没有符合条件的文件。", "No matching files.")));
            }
            filter.oninput = () => {
                outcomesView.query = filter.value.trim();
                outcomesView.limit = 20;
                draw();
            };
            kind.onchange = () => {
                outcomesView.kind = kind.value;
                outcomesView.limit = 20;
                draw();
            };
            projectFilter.onchange = () => {
                outcomesView.project = projectFilter.value;
                outcomesView.limit = 20;
                draw();
            };
            let revision = 0;
            outcomesView.refresh = async () => {
                const requested = ++revision;
                try {
                    const latest = await api("/api/vault");
                    if (ticket !== outcomesView.version || revision !== requested || state.layout !== "outcomes" || !Array.isArray(latest?.data?.items)) return;
                    data = latest.data;
                    state.vault.data = data;
                    draw();
                } catch (error) {
                    if (ticket === outcomesView.version && state.layout === "outcomes") toast(error.message);
                }
            };
            draw();
        } else {
            const results = await Promise.allSettled([ api("/api/view"), api("/api/warroom") ]);
            if (ticket !== outcomesView.version) return;
            const [view, room] = results.map(r => r.status === "fulfilled" ? r.value?.data : null);
            if (!view && !room) throw Error("交付记录暂时无法读取。");
            const projects = new Map((room?.allProjects || room?.projects || []).map(p => [ p.id, p.name ]));
            const rows = (view?.done || []).map(v => ({
                title: v.title,
                date: v.at,
                meta: [ v.identifier, v.who?.name ].filter(Boolean).join(" · "),
                images: v.images || []
            }));
            for (const [project, ledger] of Object.entries(room?.warroom?.projectLedger || {})) {
                for (const e of ledger.events || []) if (e.summary) rows.push({
                    title: e.summary,
                    date: e.ts,
                    meta: [ projects.get(project) || project, e.id ].filter(Boolean).join(" · ")
                });
            }
            rows.sort((a, b) => (Date.parse(b.date) || 0) - (Date.parse(a.date) || 0));
            list.replaceChildren();
            if (!view || !room) list.append(el("p", {
                class: "out-empty"
            }, view ? "项目交付记录暂时无法读取。" : "已完成工单暂时无法读取。"));
            for (const row of rows.slice(0, outcomesView.limit)) {
                const box = el("article", {
                    class: "out-history"
                }, el("time", {}, clock(row.date)), el("div", {}, el("h2", {}, row.title), el("small", {}, row.meta)));
                list.append(box);
            }
            if (rows.length > outcomesView.limit) list.append(el("button", {
                type: "button",
                class: "out-action wb-action",
                onclick: () => {
                    outcomesView.limit += 20;
                    void renderOutcomesPage();
                }
            }, t(`查看更多（剩余 ${rows.length - outcomesView.limit}）`, `Show more (${rows.length - outcomesView.limit} remaining)`)));
            if (!rows.length && view && room) list.append(el("p", {
                class: "out-empty"
            }, t("暂无交付记录。", "No deliveries yet.")));
        }
    } catch (error) {
        if (ticket !== outcomesView.version) return;
        list.replaceChildren(el("p", {
            class: "out-empty"
        }, error.message), el("button", {
            type: "button",
            class: "out-action wb-action",
            onclick: renderOutcomesPage
        }, "重新读取"));
    }
}

if (typeof module !== "undefined" && module.exports) module.exports = {
    outcomeOverview: outcomeOverview,
    outcomeKind: outcomeKind,
    outcomeItems: outcomeItems,
    outcomeGroups: outcomeGroups
};

(() => {
    "use strict";
    const list = v => Array.isArray(v) ? v : [];
    const text = v => typeof v === "string" ? v.trim() : "";
    const key = v => text(v).toLowerCase();
    const refs = row => [ row.id, row.issueId, row.identifier ].filter(Boolean);
    const clients = {
        ios: "iOS",
        android: "Android",
        mac: "macOS",
        windows: "Windows"
    };
    const groupIds = [ ...Object.keys(clients), "shared", "server", "unknown" ];
    const issueStates = [ "blocked", "evidence", "owner", "dependency", "paused", "unknown", "running", "queued", "pending", "backlog" ];
    const checkStates = [ "blocked", "conflict", "observed", "missing", "unclassified", "verified" ];
    const groupsOf = stage => stage.platform_progress?.schema === 1 ? stage.platform_progress.groups : null;
    function platformOwners(groups) {
        const owners = new Map;
        for (const id of groupIds) for (const card of list(groups?.[id]?.open_ids)) {
            if (text(card)) owners.set(card, owners.has(card) && owners.get(card) !== id ? null : id);
        }
        return owners;
    }
    const stageCards = stage => new Set([ ...list(stage.gate), ...list(stage.moving), ...list(stage.critical).map(c => c.id), ...list(stage.criteria).flatMap(c => list(c.cards)) ].filter(Boolean));
    const projectNames = p => p ? [ p.id, p.name, ...list(p.keywords) ].map(key).filter(Boolean) : [];
    function milestones(road) {
        return list(road?.milestones);
    }
    function initialProject(road, projects) {
        const focus = milestones(road).filter(s => s.key && s.key === road?.current);
        if (focus.length !== 1) return "portfolio";
        const id = key(focus[0].project);
        const matches = list(projects).filter(p => p?.id && projectNames(p).includes(id));
        return matches.length === 1 ? matches[0].id : "portfolio";
    }
    function model(data, project) {
        const room = data.warroom || {}, system = room.system || {}, road = system.roadmap || {};
        const names = projectNames(project);
        const stages = milestones(road).filter(s => !project || names.includes(key(s.project)));
        const pauses = new Map;
        for (const d of list(road.directives)) {
            if (d.effect !== "hold" || d.ended) continue;
            for (const id of list(d.match?.cards)) if (!list(d.match?.except).includes(id)) pauses.set(id, text(d.text) || text(d.id));
        }
        const markWait = w => pauses.has(w.card) || w.lane === "held" ? {
            ...w,
            lane: "held",
            why: pauses.get(w.card) || w.why
        } : w;
        const ids = new Set(stages.flatMap(s => [ ...stageCards(s), ...groupIds.flatMap(id => list(groupsOf(s)?.[id]?.open_ids)) ]));
        const stageKeys = new Set(stages.map(s => s.key).filter(Boolean));
        const work = [], hints = [], seen = new Set;
        for (const kind of [ "doing", "campaigns", "done" ]) {
            for (const row of list(data[kind])) {
                const own = refs(row), parent = [ row.parent?.id, row.parent?.identifier ].filter(Boolean);
                if (own.some(id => seen.has(id))) continue;
                const declared = key(row.projectId);
                const match = !project || (declared ? names.includes(declared) : [ ...own, ...parent ].some(id => ids.has(id)));
                const titleHint = project && !declared && names.some(n => [ row.title, row.parent?.title ].some(t => key(t).includes(n)));
                if (!match && !titleHint) continue;
                own.forEach(id => seen.add(id));
                (match ? work : hints).push({
                    row: row,
                    kind: kind
                });
            }
        }
        const known = new Set([ ...ids, ...work.flatMap(({row: row}) => refs(row)) ]);
        const belongs = r => !project || (text(r.projectId) ? names.includes(key(r.projectId)) : stageKeys.has(r.milestone) || known.has(r.card));
        const waits = list(system.waits).filter(belongs).map(markWait);
        const ends = system.ends || {};
        const platforms = [ ...new Set([ ...Object.keys(ends), ...waits.map(w => w.end).filter(Boolean) ]) ].map(id => ({
            id: id,
            name: text(ends[id]?.name) || id,
            running: list(ends[id]?.running).filter(belongs),
            waiting: waits.filter(w => w.end === id)
        })).filter(p => p.running.length || p.waiting.length);
        const builds = project ? list(system.build_history).filter(g => names.includes(key(g?.project))) : [];
        return {
            builds: builds,
            stages: stages,
            current: stages.find(s => s.key && s.key === road.current),
            work: work,
            hints: hints,
            platforms: platforms,
            waits: waits,
            pauses: pauses
        };
    }
    function stageView(data, stage) {
        const cards = stageCards(stage);
        const groups = groupsOf(stage);
        const steps = new Map, open = platformOwners(groups);
        for (const card of open.keys()) cards.add(card);
        for (const id of groupIds) {
            const group = groups?.[id];
            for (const step of list(group?.next)) if (text(step?.card) && open.get(step.card) === id) steps.set(step.card, step);
        }
        const belongs = r => r.milestone ? r.milestone === stage.key : cards.has(r.card);
        const platforms = data.platforms.map(p => ({
            ...p,
            running: p.running.filter(belongs),
            waiting: p.waiting.filter(belongs)
        })).filter(p => p.running.length || p.waiting.length);
        const waits = data.waits.filter(belongs);
        const waiting = new Map(waits.map(w => [ w.card, w ]).filter(([id]) => id));
        const keyCards = new Map(list(stage.critical).filter(c => text(c?.id)).map(c => [ c.id, c ]));
        for (const [id, w] of waiting) if (!keyCards.has(id)) keyCards.set(id, {
            id: id,
            title: w.title
        });
        for (const id of list(stage.gate)) if (text(id) && !keyCards.has(id)) keyCards.set(id, {
            id: id
        });
        const tasks = [ ...keyCards.values() ].map(c => {
            const wait = waiting.get(c.id);
            const work = data.work.find(({row: row}) => refs(row).includes(c.id)), item = work?.row;
            const run = platforms.flatMap(p => p.running).find(r => r.card === c.id);
            const owner = text(item?.who?.name) || list(run?.agents).filter(a => text(a)).join("、");
            const step = steps.get(c.id);
            const active = run ? "running" : [ "running", "queued" ].includes(step?.state) ? step.state : "";
            const held = !active && (wait?.lane === "held" || step?.state === "paused" || data.pauses.has(c.id));
            const settled = work?.kind === "done" || !open.has(c.id) && list(stage.gate).includes(c.id) && (Array.isArray(stage.gate_open) ? !stage.gate_open.includes(c.id) : stage.gates_done === true);
            const platform = step?.reason === "conflict" ? null : open.get(c.id);
            const recommend = !settled && !active && !held && (!groups || !!platform);
            return {
                id: c.id,
                title: text(c.title) || text(item?.title) || text(wait?.title) || c.id,
                platform: platform,
                stepState: text(step?.state),
                stepReason: text(step?.reason),
                stepAction: text(step?.action),
                owner: owner,
                recommend: recommend,
                why: active ? "" : held ? data.pauses.get(c.id) || text(wait?.why) || text(step?.action) : text(wait?.why),
                next: recommend ? text(wait?.next) : "",
                lane: active || (held ? "held" : c.lane === "await_evidence" || wait?.lane === "await_evidence" || /^待补证据/.test(text(wait?.why)) ? "await_evidence" : text(c.lane) || text(wait?.lane))
            };
        });
        return {
            platforms: platforms,
            tasks: tasks
        };
    }
    function stageOverview(review, stage) {
        const {tasks: tasks, platforms: platforms} = stageView(review, stage);
        const rank = row => row.lane === "owner" ? 0 : row.lane === "main_session" ? 1 : row.why || row.lane === "wait_dep" ? 2 : row.lane === "agent_qa" ? 3 : 4;
        const actionable = tasks.filter(r => r.recommend && r.title !== r.id).sort((a, b) => rank(a) - rank(b));
        const instructions = [];
        for (const row of actionable) {
            const match = clients[row.platform] && instructions.find(batch => batch.every(r => clients[r.platform] && r.platform !== row.platform) && [ "title", "lane", "owner", "why", "next", "stepState", "stepReason", "stepAction" ].every(k => batch[0][k] === row[k]));
            if (match) match.push(row); else if (instructions.length < 3) instructions.push([ row ]);
        }
        const criteria = list(stage.criteria);
        return {
            next: stage.complete ? [] : actionable.slice(0, 3),
            instructions: stage.complete ? [] : instructions,
            paused: tasks.filter(r => r.lane === "held").length,
            active: new Set(platforms.flatMap(p => p.running.map(r => r.card)).filter(Boolean)).size,
            total: criteria.length,
            met: Number.isFinite(stage.criteria_met) ? stage.criteria_met : criteria.filter(c => c.state === "已达成" || c.state === "met").length,
            taskCount: tasks.length
        };
    }
    function delivery(review, end) {
        const events = [];
        for (const g of list(review.builds)) {
            if (end && ({
                macos: "mac",
                win: "windows",
                "windows-x64": "windows"
            }[key(g.platform)] || key(g.platform)) !== end) continue;
            if (!/^[a-zA-Z0-9 ._-]{1,24}$/.test(text(g.platform)) || !/^v?\d+(?:\.\d+){0,5}(?:-[a-zA-Z]+\d*)?$/.test(text(g.version))) continue;
            for (const b of list(g.builds)) {
                if (!Number.isSafeInteger(b?.build) || b.build < 0) continue;
                const has = stage => list(b.stages).includes(stage) && /^DAY-[1-9]\d*(?:#[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})?$/i.test(text(b.evidence?.[stage])) && Number.isFinite(Date.parse(text(b.observed_at?.[stage])));
                if (has("available")) events.push({
                    platform: g.platform,
                    version: g.version,
                    number: b.build,
                    at: b.observed_at.available,
                    experienced: has("experienced"),
                    verified: has("verified")
                });
            }
        }
        return events.sort((a, b) => Date.parse(b.at) - Date.parse(a.at) || b.number - a.number)[0] || null;
    }
    function platformView(review, stage) {
        const groups = groupsOf(stage);
        if (!groups || !groupIds.some(id => groups[id])) return [];
        const criteria = new Map(list(stage.criteria).map(c => [ c.id, c ]));
        const linked = r => !r.milestone || r.milestone === stage.key;
        const waits = new Map(review.waits.filter(linked).map(w => [ w.card, w ]));
        const titles = new Map(review.work.flatMap(({row: row}) => refs(row).map(id => [ id, text(row.title) ])));
        for (const p of review.platforms) for (const run of p.running.filter(linked)) titles.set(run.card, text(run.title));
        for (const c of list(stage.critical)) titles.set(c.id, text(c.title));
        const owners = platformOwners(groups);
        return groupIds.map(id => {
            const group = groups[id] || {};
            const receipts = new Map;
            for (const item of list(group.checks)) {
                if (!text(item?.id)) continue;
                const prior = receipts.get(item.id);
                const criterion = criteria.get(item.id);
                const state = !criterion || !checkStates.includes(item.state) || prior && (prior.state !== item.state || prior.ref !== text(item.ref)) ? "conflict" : item.state === "verified" && ![ "已达成", "met" ].includes(criterion.state) ? "observed" : item.state;
                receipts.set(item.id, {
                    id: item.id,
                    state: state,
                    title: text(criteria.get(item.id)?.text) || item.id,
                    ref: state === "conflict" ? "" : text(item.ref)
                });
            }
            const checks = [ ...receipts.values() ].sort((a, b) => checkStates.indexOf(a.state) - checkStates.indexOf(b.state));
            const verified = checks.filter(c => c.state === "verified").length;
            const steps = new Map(list(group.next).filter(s => text(s?.card)).map(s => [ s.card, s ]));
            const cards = [ ...new Set(list(group.open_ids).filter(v => text(v))) ];
            const conflict = cards.some(card => owners.get(card) !== id);
            const valid = !conflict && Number.isSafeInteger(group.done) && group.done >= 0 && Number.isSafeInteger(group.total) && group.total === group.done + cards.length;
            const issues = cards.filter(card => owners.get(card) === id).map(card => {
                const step = steps.get(card), wait = waits.get(card);
                const held = review.pauses.has(card) || wait?.lane === "held";
                const active = step ? [ "running", "queued" ].includes(step.state) && step.state : list(group.running).includes(card) && "running";
                const state = active || (held ? "paused" : step ? issueStates.includes(step.state) ? step.state : "unknown" : list(group.waiting_evidence).includes(card) ? "evidence" : list(group.backlog_ids).includes(card) ? "backlog" : "unknown");
                const why = state === "paused" ? review.pauses.get(card) || text(wait?.why) || text(step?.action) : active ? "" : text(wait?.why);
                const next = state === "paused" ? "" : text(step?.action) || text(wait?.next);
                return {
                    card: card,
                    state: state,
                    title: text(wait?.title) || titles.get(card) || card,
                    why: why,
                    next: next
                };
            }).sort((a, b) => issueStates.indexOf(a.state) - issueStates.indexOf(b.state));
            const gap = checks.find(c => c.state !== "verified");
            const first = issues[0];
            const state = conflict ? "conflict" : gap?.state === "blocked" ? "blocked" : first?.state || gap?.state || (verified ? "verified" : valid && group.total ? "closed" : "empty");
            const candidates = gap?.state === "blocked" ? issues.filter(i => [ "blocked", "dependency", "owner", "evidence", "paused" ].includes(i.state) && (gap.ref ? i.card === gap.ref : list(criteria.get(gap.id)?.cards).includes(i.card))) : [];
            const blocker = candidates.length === 1 ? candidates[0] : null;
            const lead = state === "conflict" ? "" : gap?.state === "blocked" ? blocker?.why || blocker?.next : first ? first.why || (first.title !== first.card ? first.title : first.next || first.card) : gap?.title;
            const build = clients[id] && stage === review.current ? delivery(review, id) : null;
            return {
                id: id,
                checks: checks,
                verified: verified,
                issues: issues,
                state: state,
                lead: lead,
                build: build,
                done: valid ? group.done : null,
                total: valid ? group.total : null
            };
        }).filter(p => clients[p.id] || p.total || p.checks.length || p.issues.length || p.state === "conflict");
    }
    const choices = new Map, expanded = new Map;
    function liveSnapshot(system, connected, now = Date.now()) {
        const age = now - Date.parse(system?.updated_at);
        if (!connected || !Number.isFinite(age) || age < -5e3 || age >= 9e5) return "old";
        return system.live?.dispatch === true ? "on" : system.live?.dispatch === false ? "off" : "unknown";
    }
    function render(data, project, projects, {el: el, openProject: openProject, follow: follow, connected: connected = true}) {
        const en = document.documentElement.dataset.uiLang === "en";
        const t = (zh, english) => en ? english : zh;
        const review = model(data, project), room = data.warroom || {};
        const ns = project?.id || "portfolio";
        const live = liveSnapshot(room.system, connected);
        const root = el("section", {
            class: "project-roadmap",
            "data-pr-live": live,
            "aria-label": t("项目进展", "Project progress")
        });
        const empty = v => el("p", {
            class: "pr-empty"
        }, v);
        const meta = (v, cls = "") => v ? el("span", {
            class: "pr-meta " + cls
        }, v) : null;
        const name = s => text(s.name) || text(s.key) || t("未命名阶段", "Untitled stage");
        const shortName = s => /^v?\d+(?:\.\d+){0,5}(?:-[a-z]+\d*)?$/i.test(text(s.key)) ? text(s.key) : name(s);
        const heading = (title, n) => el("div", {
            class: "pr-section-head"
        }, el("h4", {}, title), n == null ? null : meta(String(n), "pr-count"));
        const riskWords = {
            done: t("已完成", "Complete"),
            on_track: t("按计划", "On track"),
            at_risk: t("有风险", "At risk"),
            late: t("已逾期", "Overdue"),
            later: t("后续阶段", "Upcoming")
        };
        const laneWords = {
            await_evidence: t("待补证据", "Needs evidence"),
            agent_qa: t("待验收", "In review"),
            agent_build: t("工程执行", "Engineering"),
            owner: t("等负责人", "Awaiting owner"),
            running: t("执行中", "Running"),
            queued: t("排队中", "Queued"),
            held: t("已暂停", "Paused"),
            main_session: t("等主会话", "Awaiting lead"),
            wait_dep: t("等前置工单", "Awaiting dependency"),
            close: t("待关单", "Ready to close"),
            ready: t("待处理", "Pending"),
            parent: t("主线工单", "Parent issue")
        };
        const risk = s => s.complete === true ? riskWords.done : s.by_platform === true && s.gates_done === true && list(s.criteria).length ? t("已发版", "Released") : riskWords[s.risk] || text(s.risk);
        const stateTag = (v, type) => v ? el("span", {
            class: "pr-status wb-state",
            "data-tone": type
        }, v) : null;
        const followButton = (id, title, focus) => id && follow ? el("button", {
            class: "pr-link wb-action",
            type: "button",
            "data-pr-focus": focus,
            onclick: () => follow(id, title)
        }, t("追问", "Follow up")) : null;
        const names = {
            ...clients,
            shared: t("跨端共用", "Shared"),
            server: t("服务端", "Server"),
            unknown: t("未归类", "Unclassified")
        };
        function clientBoard(stage, rows) {
            const words = {
                blocked: t("受阻", "Blocked"),
                evidence: t("待补证据", "Needs evidence"),
                owner: t("待确认", "Awaiting decision"),
                dependency: t("等前置任务", "Dependency"),
                paused: t("已暂停", "Paused"),
                unknown: t("待核对", "Needs review"),
                running: t("执行中", "Running"),
                queued: t("排队中", "Queued"),
                pending: t("待处理", "Pending"),
                backlog: t("待排期", "Backlog"),
                observed: t("待复核", "Observed"),
                missing: t("缺验收记录", "No receipt"),
                conflict: t("记录冲突", "Conflict"),
                unclassified: t("待归类", "Unclassified"),
                verified: t("已核验", "Verified"),
                closed: t("工单已完成", "Issues closed"),
                empty: t("暂无记录", "No records")
            };
            const tag = state => stateTag(words[state], [ "blocked", "evidence", "owner", "dependency", "conflict" ].includes(state) ? "warn" : state === "verified" ? "done" : state === "running" ? "live" : "neutral");
            const scope = ns + ":clients:" + (stage.key || stage.name);
            const panelId = "pr-client-panel";
            const board = el("section", {
                class: "pr-clients",
                "aria-label": t("各端进展", "Platform progress")
            });
            const grid = el("div", {
                class: "pr-client-grid"
            }), other = el("div", {
                class: "pr-group-list"
            });
            const note = el("p", {
                class: "pr-client-note"
            }, t("同一验收项可涉及多端，版本总数按项去重。", "Checks can cover multiple platforms. Each counts once in the milestone."));
            const panel = el("section", {
                class: "pr-client-detail",
                id: panelId,
                tabindex: "-1",
                "data-pr-focus": "client-panel",
                hidden: true
            });
            const triggers = new Map;
            const checksText = p => p.checks.length ? t("验收 ", "Checks ") + p.verified + " / " + p.checks.length : t("未分配验收项", "No checks assigned");
            const issueText = p => p.total ? t("工单完成 ", "Issues closed ") + p.done + " / " + p.total : p.total === 0 ? t("无关联工单", "No linked issues") : t("工单数待核对", "Issue count pending");
            function select(p, event) {
                expanded.set(scope, p?.id);
                for (const [id, button] of triggers) button.setAttribute("aria-expanded", String(id === p?.id));
                panel.hidden = !p;
                panel.replaceChildren();
                if (!p) return;
                const close = () => {
                    select(null);
                    triggers.get(p.id).focus();
                };
                const heading = names[p.id] + t(" · 验收与工单", " · Checks and issues");
                panel.setAttribute("aria-label", heading);
                const gaps = p.checks.filter(c => c.state !== "verified"), passed = p.checks.filter(c => c.state === "verified");
                const checksLabel = t("待验收", "Outstanding checks") + " · " + gaps.length;
                const issuesLabel = t("未完成工单", "Open issues") + " · " + p.issues.length;
                const checks = el("div", {
                    id: panelId + "-checks"
                }, el("h5", {}, checksLabel));
                const item = c => el("article", {
                    class: "pr-client-item"
                }, el("div", {}, tag(c.state), meta([ c.id, c.ref ].filter(Boolean).join(" · "), "priv-mask")), el("strong", {
                    class: "priv-mask"
                }, c.title));
                checks.append(...gaps.map(item));
                if (!p.checks.length) checks.append(empty(t("该版本还没有分配到此端的验收项。", "No checks assigned here for this milestone.")));
                if (passed.length) {
                    const passedKey = scope + ":" + p.id + ":passed";
                    const verified = el("details", {
                        class: "pr-passed wb-disclosure",
                        open: expanded.get(passedKey) || false
                    }, el("summary", {
                        "data-pr-focus": "client-passed-" + p.id
                    }, t("已核验", "Verified") + " · " + passed.length), ...passed.map(item));
                    verified.addEventListener("toggle", () => {
                        if (verified.isConnected) expanded.set(passedKey, verified.open);
                    });
                    checks.append(verified);
                }
                const issues = el("div", {
                    id: panelId + "-issues"
                }, el("h5", {}, issuesLabel));
                if (p.state === "conflict") issues.append(empty(t("记录冲突，需核对归属。", "Conflicting records need review."))); else if (!p.issues.length) issues.append(empty(p.total == null ? t("工单记录待核对。", "Issue records need review.") : t("没有未完成的工单。", "No open issues.")));
                for (const r of p.issues) {
                    const action = r.next && r.next !== r.why ? r.next : "";
                    issues.append(el("article", {
                        class: "pr-client-item"
                    }, el("div", {}, tag(r.state), meta(r.card, "priv-mask"), followButton(r.card, r.title, "client-follow-" + r.card)), r.title !== r.card ? el("strong", {
                        class: "priv-mask"
                    }, r.title) : null, r.why ? el("p", {
                        class: "priv-mask"
                    }, r.why) : null, action ? el("p", {
                        class: "priv-mask pr-action"
                    }, t("下一步　", "Next　") + action) : null));
                }
                const paneKey = scope + ":" + p.id + ":pane";
                const panes = new Map;
                const switchPane = id => {
                    expanded.set(paneKey, id);
                    for (const [type, btn] of panes) btn.setAttribute("aria-pressed", String(id === type));
                    panel.setAttribute("data-pane", id);
                };
                for (const [id, label] of [ [ "checks", checksLabel ], [ "issues", issuesLabel ] ]) {
                    panes.set(id, el("button", {
                        type: "button",
                        "aria-controls": panelId + "-" + id,
                        "data-pr-focus": "client-pane-" + id,
                        onclick: () => switchPane(id)
                    }, label));
                }
                switchPane(expanded.get(paneKey) || (!gaps.length && p.issues.length ? "issues" : "checks"));
                panel.append(el("div", {
                    class: "pr-task-top"
                }, el("h4", {}, heading), el("button", {
                    type: "button",
                    class: "wb-action",
                    "data-pr-focus": "client-close",
                    onclick: close
                }, t("收起", "Collapse"))), el("div", {
                    class: "pr-panes",
                    role: "group",
                    "aria-label": heading
                }, ...panes.values()), el("div", {
                    class: "pr-client-columns"
                }, checks, issues));
                if (event?.detail === 0) panel.focus({
                    preventScroll: true
                });
                if (event && panel.getBoundingClientRect && panel.getBoundingClientRect().top > window.innerHeight - 240) panel.scrollIntoView({
                    block: "start"
                });
                if (event) panel.firstElementChild?.scrollIntoView({
                    block: "nearest"
                });
            }
            for (const p of rows) {
                const client = !!clients[p.id];
                const button = el("button", {
                    type: "button",
                    class: client ? "pr-client" : "pr-group",
                    "data-end": p.id,
                    "data-pr-focus": "client-" + p.id,
                    "aria-expanded": "false",
                    "aria-controls": panelId,
                    onclick: e => select(expanded.get(scope) === p.id ? null : p, e)
                }, el("span", {
                    class: "pr-client-head"
                }, el("strong", {}, names[p.id]), tag(p.state)), el("span", {
                    class: "pr-client-counts"
                }, el("span", {}, checksText(p)), p.total === 0 && !client ? null : el("span", {}, issueText(p))));
                if (client) {
                    if (p.checks.length) button.append(el("progress", {
                        value: p.verified,
                        max: p.checks.length,
                        "aria-hidden": "true"
                    }));
                    const check = p.checks.find(c => c.state === "blocked");
                    const lead = p.lead || check && t("待核验 · ", "To verify　") + check.title;
                    if (lead) button.append(el("span", {
                        class: "pr-client-lead priv-mask"
                    }, lead));
                    if (p.build) button.append(meta(t("最近开放 ", "Last available ") + p.build.version + " (" + p.build.number + ")", "pr-client-build priv-mask"));
                }
                triggers.set(p.id, button);
                (client ? grid : other).append(button);
            }
            board.append(grid);
            if (other.children.length) board.append(other);
            board.append(note, panel);
            board.addEventListener("keydown", e => {
                const id = expanded.get(scope);
                if (e.key === "Escape" && triggers.has(id)) {
                    e.stopPropagation();
                    select(null);
                    triggers.get(id).focus();
                }
            });
            const selected = rows.find(p => p.id === expanded.get(scope));
            if (selected) select(selected);
            return board;
        }
        function stageDetail(stage) {
            const {platforms: platforms, tasks: tasks} = stageView(review, stage);
            const criteria = list(stage.criteria);
            const scope = project?.name || projects.find(p => [ p.id, p.name, ...list(p.keywords) ].some(v => key(v) && key(v) === key(stage.project)))?.name || text(stage.project);
            const hero = el("div", {
                class: "pr-stage-heading"
            }, el("div", {}, meta([ scope, text(stage.key) !== name(stage) ? text(stage.key) : "" ].filter(Boolean).join(" / "), "pr-kicker priv-mask"), el("h3", {
                class: "priv-mask"
            }, name(stage))), stateTag(risk(stage), stage.complete ? "done" : [ "at_risk", "late" ].includes(stage.risk) ? "warn" : "neutral"));
            const measurements = [];
            if (Number.isFinite(stage.done) && Number.isFinite(stage.total)) measurements.push(t("工单完成 ", "Issues completed ") + stage.done + " / " + stage.total);
            if (Number.isFinite(stage.criteria_met) && criteria.length) measurements.push(t("验收达标 ", "Criteria met ") + stage.criteria_met + " / " + criteria.length);
            if (stage.due) measurements.push(t("截止 ", "Due ") + stage.due);
            if (stage.after) {
                const prior = review.stages.find(s => s.key === stage.after);
                measurements.push(t("前序 ", "After ") + (prior ? name(prior) : stage.after));
            }
            const scopeEl = el("div", {
                class: "pr-detail-heading"
            }, hero, stage.why ? el("p", {
                class: "pr-reason priv-mask"
            }, stage.why) : null, measurements.length ? el("div", {
                class: "pr-metrics"
            }, ...measurements.map(v => el("span", {}, v))) : null);
            const activity = el("div", {
                class: "pr-platforms"
            }, heading(t("各端进展", "Platform progress"), platforms.length || null));
            for (const p of platforms) {
                const line = (r, waiting) => el("div", {
                    class: "pr-platform-line"
                }, stateTag(waiting && r.lane === "held" ? t("已暂停", "Paused") : waiting ? t("待处理", "Waiting") : t("在做", "Running"), waiting && r.lane === "held" ? "neutral" : waiting ? "warn" : "live"), el("div", {}, el("strong", {
                    class: "priv-mask"
                }, text(r.title) || r.card), meta([ r.card, ...list(r.agents), waiting ? text(r.why) : "" ].filter(Boolean).join(" · "), "pr-row-note priv-mask")));
                activity.append(el("section", {
                    class: "pr-platform"
                }, el("h5", {}, p.name), el("div", {}, ...p.running.map(r => line(r, false)), ...p.waiting.map(r => line(r, true)))));
            }
            if (!platforms.length) activity.append(empty(t("这个阶段还没有关联的平台工单。", "No platform issues are linked to this stage.")));
            const critical = el("section", {
                class: "pr-critical"
            }, heading(t("关键工单与下一步", "Critical work and next steps"), tasks.length || null));
            for (const row of tasks) critical.append(el("article", {
                class: "pr-task"
            }, el("div", {
                class: "pr-task-top"
            }, el("strong", {
                class: "priv-mask"
            }, row.title), followButton(row.id, row.title, "task-follow-" + row.id)), meta([ names[row.platform], row.id, row.owner || t("负责人未登记", "Owner unrecorded"), row.lane === "held" ? laneWords.held : "", row.why || (row.lane !== "held" ? laneWords[row.lane] || row.lane : "") ].filter(Boolean).join(" · "), "pr-row-note priv-mask"), row.next ? el("p", {
                class: "pr-next priv-mask"
            }, t("下一步　", "Next　") + row.next) : null));
            if (!tasks.length) critical.append(empty(t("暂无关键工单或等待记录。", "No critical issues or waits recorded.")));
            const evidence = el("aside", {
                class: "pr-evidence"
            }, heading(t("验收与证据", "Acceptance and evidence"), criteria.length || null));
            for (const c of criteria) {
                const met = c.state === "已达成" || c.state === "met";
                const ref = list(c.cards).filter(v => text(v)).join(" · ");
                evidence.append(el("article", {
                    class: "pr-criterion"
                }, el("div", {
                    class: "pr-criterion-meta"
                }, meta(text(c.id), "pr-ref"), stateTag(text(c.state), met ? "done" : "neutral")), el("strong", {
                    class: "priv-mask"
                }, text(c.text) || text(c.id)), c.evidence ? el("p", {
                    class: "pr-evidence-text priv-mask"
                }, text(c.evidence)) : null, !c.evidence && met ? meta(t("未附证据说明", "No evidence note attached"), "pr-row-note") : null, ref ? meta(ref, "pr-row-note priv-mask") : null));
            }
            if (!criteria.length) evidence.append(empty(t("这个阶段还没有验收项。", "No criteria recorded for this stage.")));
            const overview = stageOverview(review, stage);
            const header = el("div", {
                class: "pr-overview-head"
            }, el("div", {}, el("h3", {
                class: "priv-mask"
            }, name(stage)), stateTag(risk(stage), stage.complete ? "done" : [ "at_risk", "late" ].includes(stage.risk) ? "warn" : "neutral")), overview.total ? el("div", {
                class: "pr-acceptance"
            }, el("span", {}, t("验收达标", "Acceptance")), el("strong", {}, `${overview.met} / ${overview.total}`), el("progress", {
                value: Math.max(0, Math.min(overview.met, overview.total)),
                max: overview.total,
                "aria-label": t("验收达标数量", "Acceptance criteria met")
            })) : null);
            const short = el("div", {
                class: "pr-overview"
            }, stage !== review.current ? meta(t("正在查看", "Viewing"), "pr-view-label") : null, header);
            const bits = [];
            if (overview.active) bits.push(t(`${overview.active} 项正在做`, `${overview.active} running`));
            if (overview.paused) bits.push(t(`${overview.paused} 项暂缓`, `${overview.paused} paused`));
            if (stage.due) bits.push(t("截止 ", "Due ") + stage.due);
            if (bits.length) short.append(el("p", {
                class: "pr-summary-meta"
            }, bits.join(" · ")));
            const rows = project?.id === "daybook" ? platformView(review, stage) : [];
            if (rows.length) short.append(clientBoard(stage, rows));
            if (overview.instructions.length) {
                const next = el("div", {
                    class: "pr-next-list"
                }, el("h4", {}, t("下一步", "Next steps")));
                for (const batch of overview.instructions) {
                    const row = batch[0], note = row.why || row.next;
                    const sameTitle = overview.instructions.some(other => other !== batch && other[0].title === row.title);
                    const labels = batch.map(r => [ names[r.platform], sameTitle ? r.id : "" ].filter(Boolean).join(" · ")).filter(Boolean);
                    next.append(el("article", {
                        class: "pr-next-row"
                    }, labels.length ? el("div", {
                        class: "pr-next-platforms priv-mask"
                    }, ...labels.map(v => el("span", {}, v))) : null, el("div", {
                        class: "pr-next-text"
                    }, el("strong", {
                        class: "priv-mask"
                    }, row.title), note && note !== laneWords[row.lane] ? el("p", {
                        class: "priv-mask"
                    }, note) : null), stateTag(laneWords[row.lane] || "", row.lane === "owner" || row.lane === "main_session" || row.why ? "warn" : "neutral")));
                }
                short.append(next);
            } else if (!rows.some(p => p.issues.length || p.state === "conflict")) {
                short.append(empty(stage.complete ? t("本阶段已完成。", "This stage is complete.") : t("暂无建议的下一步。", "No next step suggested.")));
            }
            const detailKey = ns + ":" + (stage.key || stage.name);
            const details = el("details", {
                class: "pr-stage-disclosure wb-disclosure",
                open: expanded.get(detailKey) || false
            }, el("summary", {
                "data-pr-focus": "stage-details"
            }, t("完整进展与验收证据", "Full progress & evidence"), el("small", {}, t(`${criteria.length} 项验收 · ${tasks.length} 张关联任务`, `${criteria.length} ${criteria.length === 1 ? "criterion" : "criteria"} · ${tasks.length} ${tasks.length === 1 ? "issue" : "issues"}`))), scopeEl, el("div", {
                class: "pr-columns"
            }, el("div", {
                class: "pr-main"
            }, activity, critical), evidence));
            details.addEventListener("toggle", () => {
                if (details.isConnected) expanded.set(detailKey, details.open);
            });
            return el("div", {
                class: "pr-stage-body"
            }, short, details);
        }
        if (!project) {
            const registry = el("div", {
                class: "pr-registry"
            });
            for (const p of projects) {
                const pm = model(data, p);
                const stages = pm.stages.map(s => {
                    const info = stageOverview(pm, s);
                    return el("span", {
                        class: "pr-portfolio-stage" + (s === pm.current ? " current" : "")
                    }, el("strong", {}, shortName(s)), el("small", {}, info.total ? `${info.met}/${info.total}` : risk(s) || t("待更新", "Pending")), s === pm.current ? el("span", {
                        class: "pr-current-dot",
                        "aria-label": t("当前阶段", "Current stage")
                    }) : null);
                });
                const detail = pm.current ? name(pm.current) : pm.stages.length ? t("已登记阶段", "Milestones recorded") : t("暂无版本路线", "No roadmap recorded");
                registry.append(el("button", {
                    class: "pr-project",
                    type: "button",
                    onclick: () => openProject(p.id)
                }, el("span", {
                    class: "pr-project-name"
                }, p.name, el("span", {
                    class: "pr-arrow",
                    "aria-hidden": "true"
                }, "↗")), el("span", {
                    class: "pr-project-desc priv-mask"
                }, detail), stages.length ? el("span", {
                    class: "pr-portfolio-stages"
                }, ...stages) : null));
            }
            root.append(el("section", {
                class: "pr-index"
            }, heading(t("项目", "Projects"), projects.length), registry));
        }
        const section = el("section", {
            class: "pr-road wb-surface"
        }, heading(t("版本进度", "Version progress"), review.stages.length || null));
        if (!review.stages.length) {
            section.append(empty(project ? t("还没有归属本项目的阶段。下方可查阅现有资料和关联工单。", "No milestones are assigned to this project. Project records and work are below.") : t("尚未收到阶段记录。可选择项目查看资料、工单和归档文件。", "No milestones reported. Select a project for its records, issues and files.")));
            root.append(section);
            return root;
        }
        const rail = el("div", {
            class: "pr-stages" + (review.stages.length <= 3 ? " pr-fit" : ""),
            role: "group",
            "aria-label": t("查看版本", "View milestone")
        }), detail = el("div", {
            class: "pr-selected",
            id: "pr-stage-detail"
        });
        let selected = review.stages.find(s => (s.key || s.name) === choices.get(ns)) || review.current || review.stages[0];
        let jump;
        function show(s) {
            selected = s;
            if (s === review.current) choices.delete(ns); else choices.set(ns, s.key || s.name);
            if (jump) jump.hidden = s === review.current;
            [ ...rail.children ].forEach((b, i) => b.setAttribute("aria-pressed", String(review.stages[i] === s)));
            detail.replaceChildren(stageDetail(s));
        }
        for (const [i, s] of review.stages.entries()) {
            const current = s === review.current;
            const state = current ? t("当前", "Current") : risk(s);
            const count = list(s.criteria).length ? t("验收 ", "Checks ") + stageOverview(review, s).met + "/" + s.criteria.length : "";
            rail.append(el("button", {
                class: "pr-stage",
                type: "button",
                "data-pr-focus": "stage-" + i,
                "aria-pressed": String(s === selected),
                "aria-current": current ? "step" : "false",
                "aria-controls": "pr-stage-detail",
                "aria-label": [ name(s), state, count ].filter(Boolean).join(" · "),
                onclick: () => show(s)
            }, el("span", {
                class: "pr-track" + (s.complete ? " complete" : ""),
                "aria-hidden": "true"
            }), el("span", {
                class: "pr-stage-name priv-mask"
            }, name(s)), el("span", {
                class: "pr-mobile-key priv-mask"
            }, shortName(s)), el("span", {
                class: "pr-meta pr-stage-state"
            }, state ? el("span", {}, state) : null, count ? el("span", {}, count) : null)));
        }
        detail.append(stageDetail(selected));
        if (project && review.current) {
            const m = review.current, state = room.system || {}, stats = stageOverview(review, m), last = delivery(review);
            const gaps = list(m.criteria).filter(r => r.state !== "已达成" && r.state !== "met");
            const holdWords = {
                owner: t("待确认条件或设备", "Access or device"),
                main: t("等主控", "Lead"),
                dep: t("等前置任务", "Dependency"),
                agent: t("团队跟进", "Team"),
                evidence: t("待补证据", "Evidence"),
                nocard: t("待认领", "Unassigned")
            };
            const keyId = ns + ":accept:" + m.key;
            const pending = el("details", {
                class: "pr-gaps",
                open: expanded.get(keyId) || false
            });
            pending.append(el("summary", {
                "data-pr-focus": "stage-gaps"
            }, t("还差哪些验收", "Outstanding checks"), el("span", {}, String(gaps.length))));
            pending.addEventListener("toggle", () => {
                if (pending.isConnected) expanded.set(keyId, pending.open);
            });
            for (const g of gaps) {
                const ids = list(g.cards).filter(c => typeof c === "string" && c.length < 45);
                pending.append(el("article", {}, el("div", {
                    class: "priv-mask"
                }, el("strong", {}, g.text || g.id), el("p", {}, [ g.id, holdWords[g.hold] || t("待核对", "Pending"), ids.length ? t(ids.length + " 张关联工单", ids.length + (ids.length === 1 ? " issue" : " issues")) : "" ].filter(Boolean).join(" · "))), ids.length === 1 ? followButton(ids[0], g.text || g.id) : null));
            }
            const stamp = Date.parse(state.updated_at), fresh = Number.isFinite(stamp);
            const time = fresh ? new Date(stamp).toLocaleTimeString(en ? "en-GB" : "zh-CN", {
                hour: "2-digit",
                minute: "2-digit",
                hour12: false
            }) : "";
            const count = review.stages.reduce((n, s) => n + (Number.isInteger(s.lanes?.await_evidence) ? s.lanes.await_evidence : 0), 0);
            const rows = el("div", {
                class: "pr-brief-grid"
            });
            const field = (k, v, note) => el("div", {
                class: "pr-brief-field"
            }, el("span", {}, k), el("strong", {
                class: "priv-mask"
            }, v), el("p", {
                class: "priv-mask"
            }, note));
            rows.append(field(t("当前主线", "Current focus"), shortName(m), stats.total ? t("验收通过 " + stats.met + " / " + stats.total + " 项", "Checks passed " + stats.met + " / " + stats.total) : risk(m)));
            if (last) rows.append(field(t("最近开放体验", "Last made available"), last.platform + " " + last.version + " (" + last.number + ")", last.at.slice(0, 10) + " · " + (last.experienced ? t("示例试用记录", "Sample trial recorded") : t("暂无试用记录", "No trial recorded"))));
            const concurrent = new Set(review.stages.flatMap(s => list(s.moving))).size;
            const label = live === "off" ? t("自动派单已暂停", "Auto-dispatch paused") : live === "on" ? t("模拟派单", "Simulated dispatch") : t("派单状态待确认", "Dispatch status unknown");
            rows.append(field(t("项目工作", "Project work"), label, live === "old" ? t("显示上次记录", "Last known snapshot") : t("执行中 " + concurrent + " 项", concurrent + " running") + (count ? t(" · " + count + " 张卡待补证据", " · " + count + (count === 1 ? " needs evidence" : " need evidence")) : "")));
            jump = el("button", {
                type: "button",
                class: "pr-return",
                hidden: selected === m,
                "data-pr-focus": "stage-return",
                onclick: () => {
                    show(m);
                    const button = rail.children[review.stages.indexOf(m)];
                    button.focus({
                        preventScroll: true
                    });
                    button.scrollIntoView({
                        block: "nearest",
                        inline: "nearest"
                    });
                }
            }, t("返回当前主线", "Back to current milestone"));
            const brief = el("section", {
                class: "pr-brief wb-surface"
            }, rows, el("div", {
                class: "pr-brief-foot"
            }, jump, el("span", {
                "data-old": String(live === "old")
            }, fresh ? live === "old" ? time + t(" · 等待同步", " · Sync pending") : t("数据更新于 ", "Updated ") + time : t("更新时间未知", "No timestamp"))), gaps.length ? pending : null);
            root.append(brief);
        }
        section.append(rail, detail);
        if (project) root.append(section); else {
            const all = el("details", {
                class: "pr-global-road wb-disclosure",
                open: expanded.get("portfolio:all") || false
            }, el("summary", {}, t("完整路线", "Full roadmap")), section);
            all.addEventListener("toggle", () => {
                if (all.isConnected) expanded.set("portfolio:all", all.open);
            });
            root.append(all);
        }
        return root;
    }
    globalThis.ButlerProjectRoadmap = Object.freeze({
        model: model,
        initialProject: initialProject,
        liveSnapshot: liveSnapshot,
        stageView: stageView,
        stageOverview: stageOverview,
        platformView: platformView,
        delivery: delivery,
        render: render
    });
})();

(() => {
    const workGroups = {
        decision: [ "待我决定", "Needs your decision" ],
        running: [ "执行中", "Running" ],
        blocked: [ "阻塞", "Blocked" ],
        done: [ "最近成果", "Recent completions" ],
        review: [ "待验收", "In review" ],
        queued: [ "排队中", "Queued" ],
        idle: [ "空闲工位", "Idle seats" ],
        unknown: [ "待核对", "Unconfirmed" ],
        patrol: [ "定时值守", "Scheduled work" ]
    };
    const evidenceNames = {
        decision: [ "拍板请求", "Decision request" ],
        running: [ "模拟运行记录", "Sample task run" ],
        session: [ "会话执行回执", "Live session execution" ],
        blocked: [ "工单标记阻塞", "Issue marked blocked" ],
        done: [ "完成工单", "Completed issue" ],
        review: [ "工单等待验收", "Issue in review" ],
        queued: [ "调度队列", "Scheduler queue" ],
        dispatched: [ "已派发，尚未开工", "Dispatched, not started" ],
        idle: [ "工位空闲、运行时在线、任务列表无在途工作", "Idle seat, online runtime, no active or queued tasks" ],
        unknown: [ "缺少执行记录", "No confirmed execution" ],
        expired: [ "上次记录，未确认当前状态", "Last known status, unconfirmed" ],
        patrol: [ "值守计划", "Scheduled watch" ]
    };
    function dispatchState(view, connected, now) {
        const data = view?.dispatch;
        const age = now - Date.parse(data?.asOf);
        if (connected && age >= -5e3 && age < 9e5 && typeof data?.enabled === "boolean") {
            return data.enabled ? "enabled" : "paused";
        }
        const alerts = view?.health?.alerts;
        if (data?.enabled === false || !data && Array.isArray(alerts) && alerts.some(alert => alert?.title === "自动派单已暂停")) return "lastPaused";
        return "unknown";
    }
    function classifyWork(view, {connected: connected = true, now: now = Date.now()} = {}) {
        const sample = view?.workStatus;
        const coverage = view?.workMeta?.taskCoverage;
        const stamp = sample ? sample.asOf : coverage?.asOf;
        const age = now - Date.parse(stamp);
        const fresh = connected && sample?.stale !== true && age >= -6e4 && age < 3e5;
        const dispatch = dispatchState(view, connected, now);
        const list = x => Array.isArray(x) ? x : [];
        const rows = [];
        const assigned = new Set;
        const runningIds = new Set(list(view?.doing).filter(item => item?.state === "running" && item.runId).map(item => item.runId));
        function observe(stage, source, item) {
            if (!item || !(item.q || item.title || item.name)) return;
            const id = item.identifier || item.issueId || item.id || item.key;
            if (typeof id !== "string" || !id) return;
            rows.push({
                stage: stage,
                source: source,
                id: id,
                item: item
            });
        }
        for (const item of list(view?.asks)) observe("decision", "decision", item);
        function observeTask(item) {
            const running = item?.state === "running";
            const queued = [ "queued", "dispatched" ].includes(item?.state);
            if (!running && !queued) return observe("unknown", "unknown", item);
            if (queued && runningIds.has(item.runId)) return;
            if (item.agentId) assigned.add(item.agentId);
            if (!fresh) return observe("unknown", "expired", item);
            if (running) observe("running", item.kind === "session" ? "session" : "running", item); else observe("queued", item.state, item);
        }
        for (const item of list(view?.doing)) observeTask(item);
        for (const item of list(sample?.blocked)) if (item?.status === "blocked") observe("blocked", "blocked", item);
        for (const item of list(sample?.review)) if (item?.status === "in_review") observe("review", "review", item);
        for (const item of list(view?.done)) observe("done", "done", item);
        for (const item of list(sample?.queued)) if ([ "queued", "dispatched" ].includes(item?.state)) observeTask(item);
        for (const item of list(view?.campaigns)) {
            if (!item) continue;
            if (item.queued === true) observe(fresh ? "queued" : "unknown", fresh ? "queued" : "expired", item);
            if (item.status === "blocked") observe("blocked", "blocked", item); else if (item.status === "in_review") observe("review", "review", item); else if (item.status === "standing") observe("patrol", "patrol", item); else if (item.queued !== true) observe("unknown", "unknown", item);
        }
        const aliases = new Map;
        for (const {item: item} of rows) if (item.identifier) {
            for (const id of [ item.id, item.issueId ]) if (id) aliases.set(id, item.identifier);
        }
        const groups = Object.fromEntries(Object.keys(workGroups).map(key => [ key, [] ]));
        const merged = new Map;
        const queuedIssues = new Set;
        for (const stage of Object.keys(groups)) for (const row of rows) {
            if (row.stage !== stage) continue;
            const {item: item} = row;
            const id = item.identifier || aliases.get(item.issueId) || aliases.get(item.id) || row.id;
            if (stage === "queued") {
                if (!item.runId && queuedIssues.has(id)) continue;
                if (item.runId) queuedIssues.add(id);
            }
            if (!merged.has(id)) {
                const entry = {
                    id: id,
                    title: item.q || item.title || item.name,
                    item: item,
                    evidence: [],
                    stages: []
                };
                merged.set(id, entry);
                groups[stage].push(entry);
            }
            const evidence = {
                source: row.source,
                ref: item.runId || item.targetKey || item.id || id,
                machine: item.machineName || "",
                time: item.since || item.updatedAt || item.at || "",
                dependencies: list(item.dependsOn).filter(dep => typeof dep === "string")
            };
            const existing = merged.get(id);
            if (!existing.stages.includes(stage)) existing.stages.push(stage);
            if (!existing.evidence.some(other => JSON.stringify(other) === JSON.stringify(evidence))) existing.evidence.push(evidence);
        }
        const seats = new Set;
        if (fresh && dispatch !== "paused" && dispatch !== "lastPaused") for (const item of list(sample?.idleSeats)) {
            if (!item?.id || assigned.has(item.id) || !item.name || !item.runtimeId || item.runtimeStatus !== "online" || item.status !== "idle" || seats.has(item.id)) continue;
            seats.add(item.id);
            groups.idle.push({
                id: item.id,
                title: item.name,
                item: item,
                evidence: [ {
                    source: "idle",
                    ref: item.runtimeId,
                    machine: item.runtimeName || "",
                    time: stamp,
                    dependencies: []
                } ]
            });
        }
        const linked = {
            running: 0,
            blocked: 0,
            review: 0,
            queued: 0
        };
        for (const row of merged.values()) {
            for (const stage of row.stages.slice(1)) if (stage in linked) linked[stage]++;
            const dependencies = new Set(row.evidence.flatMap(ev => ev.dependencies));
            if (dependencies.size) {
                const first = [ ...dependencies ][0];
                row.waitingFor = {
                    count: dependencies.size,
                    title: merged.get(aliases.get(first) || first)?.title
                };
            }
        }
        const linkedBlockCount = linked.blocked;
        const blockedCount = view?.counts?.blocked;
        const detailed = groups.blocked.length + linkedBlockCount;
        const reportedTotal = Number.isInteger(blockedCount) && blockedCount >= 0;
        const blockedTotal = Array.isArray(sample?.blocked) ? detailed : reportedTotal ? Math.max(detailed, blockedCount) : detailed || null;
        const reviewDetail = groups.review.length + linked.review;
        const reportedReview = view?.counts?.review;
        const reviewTotal = !Array.isArray(sample?.review) && Number.isInteger(reportedReview) ? Math.max(reviewDetail, reportedReview) : reviewDetail;
        return {
            groups: groups,
            stamp: stamp,
            fresh: fresh,
            dispatch: dispatch,
            available: !!sample,
            coverage: coverage,
            linked: linked,
            linkedBlockCount: linkedBlockCount,
            blockedCount: blockedCount,
            blockedTotal: blockedTotal,
            reviewTotal: reviewTotal
        };
    }
    const primaryGroups = [ "decision", "running", "blocked", "review", "queued" ];
    const rowLimit = key => key === "decision" ? 3 : 2;
    function linkedWorkVisible(groups, key, linked) {
        let visible = 0;
        for (const stage of primaryGroups) {
            if (stage === key) break;
            for (const row of groups[stage].slice(0, rowLimit(stage))) {
                if (row.stages.includes(key)) visible++;
            }
        }
        return linked > 0 && visible === linked;
    }
    function progressPct(progress) {
        const pct = progress?.pct;
        return progress?.exact === true && Number.isFinite(pct) && pct >= 0 && pct <= 100 ? pct : null;
    }
    function workDetail(row, stage, english = false) {
        const tr = (zh, en) => english ? en : zh;
        const parts = [];
        const stages = row.stages || [];
        if (stage !== "running" && stages.includes("running")) parts.push(tr("执行中", "Running"));
        if (row.waitingFor) {
            const {count: count, title: title} = row.waitingFor;
            parts.push(count === 1 && title ? tr("等待「" + title + "」", "Waiting for “" + title + "”") : tr("等待 " + count + " 项前置工作", "Waiting on " + count + (count === 1 ? " task" : " tasks")));
        } else if (stage !== "blocked" && stages.includes("blocked")) parts.push(tr("已阻塞", "Blocked"));
        if (stage !== "review" && stages.includes("review")) parts.push(tr("待验收", "In review"));
        if (row.evidence.some(ev => ev.source === "dispatched")) parts.push(tr("已派单，等待开始", "Assigned, awaiting start")); else if (stage !== "queued" && stages.includes("queued")) parts.push(tr("排队中", "Queued"));
        const progress = row.item.progress;
        if (stage === "running" && progress?.exact === true) {
            if (progress.label) parts.push(progress.label); else if (progressPct(progress) !== null) parts.push(progress.pct + "%");
        }
        return parts.join(" · ");
    }
    function workLine(row, stage, english = false) {
        const item = row.item;
        const blocked = row.stages?.includes("blocked") === true;
        let detail = workDetail(row, stage, english);
        if (stage !== "blocked" && blocked && row.waitingFor) {
            detail = (english ? "Blocked" : "已阻塞") + " · " + detail;
        }
        const by = [ stage === "idle" ? "" : item.who?.name || item.who?.role, item.machineName || item.runtimeName ];
        const identity = [ ...new Set(by.filter(value => value && value !== row.title)) ].join(" · ");
        return {
            detail: detail,
            identity: identity,
            blocked: blocked,
            percent: stage === "running" ? progressPct(item.progress) : null
        };
    }
    function mountCurrentWork() {
        const rail = document.getElementById("current-work-rail");
        const toggle = document.getElementById("current-work-toggle");
        if (!rail || !toggle) return;
        const desktop = matchMedia("(min-width: 1180px)");
        const english = () => document.documentElement.dataset.uiLang === "en";
        const tr = (zh, en) => english() ? en : zh;
        const word = pair => pair[english() ? 1 : 0];
        const make = (tag, cls, text) => {
            const node = document.createElement(tag);
            if (cls) node.className = cls;
            if (text != null) node.textContent = text;
            return node;
        };
        const button = (cls, label, fn) => {
            const node = make("button", cls, label);
            node.type = "button";
            node.addEventListener("click", fn);
            return node;
        };
        let view, actions, connected = false, opened = false, signature = "";
        let decisionDialog = null;
        const expanded = new Set;
        const shade = button("cw-scrim", "", () => setOpen(false));
        shade.tabIndex = -1;
        shade.setAttribute("aria-hidden", "true");
        rail.before(shade);
        const head = make("header", "cw-head");
        const title = make("h2");
        title.id = "current-work-title";
        const close = button("cw-close", "×", () => setOpen(false));
        head.append(title, close);
        rail.setAttribute("aria-labelledby", title.id);
        const body = make("div", "cw-body");
        rail.replaceChildren(head, body);
        const storageKey = () => "butler.current-work." + (desktop.matches ? "rail" : "drawer");
        function preference() {
            try {
                const stored = demoStorage.getItem(storageKey());
                if (stored !== null) return stored === "open";
            } catch {}
            return desktop.matches;
        }
        function setOpen(on, remember = true) {
            if (document.body.dataset.layout === "cockpit") {
                on = false;
                remember = false;
            }
            const was = opened, panelFocused = rail.contains(document.activeElement);
            opened = on;
            document.body.classList.toggle("current-work-open", on);
            toggle.setAttribute("aria-expanded", String(on));
            rail.hidden = !on;
            rail.inert = !on;
            shade.hidden = !on || desktop.matches;
            if (on && !desktop.matches) {
                rail.setAttribute("role", "dialog");
                rail.setAttribute("aria-modal", "true");
                if (!was || !panelFocused) close.focus({
                    preventScroll: true
                });
            } else {
                rail.removeAttribute("role");
                rail.removeAttribute("aria-modal");
                if (was && !on && (panelFocused || !desktop.matches)) {
                    const focusTarget = toggle.getClientRects().length ? toggle : [ ...document.querySelectorAll("[data-layout-btn='cockpit']") ].find(button => button.getClientRects().length);
                    if (focusTarget?.getClientRects().length) focusTarget.focus({
                        preventScroll: true
                    });
                }
            }
            if (remember) try {
                demoStorage.setItem(storageKey(), on ? "open" : "closed");
            } catch {}
            if (on) render();
        }
        toggle.setAttribute("aria-controls", rail.id);
        toggle.addEventListener("click", () => setOpen(!opened));
        desktop.addEventListener("change", () => setOpen(preference(), false));
        window.addEventListener("butler:layout", () => setOpen(preference(), false));
        document.addEventListener("keydown", e => {
            if (!opened || document.querySelector("dialog[open]")) return;
            if (e.key === "Escape" && (!desktop.matches || rail.contains(document.activeElement))) {
                e.preventDefault();
                setOpen(false);
                return;
            }
            if (desktop.matches || e.key !== "Tab") return;
            const controls = Array.from(rail.querySelectorAll("button,summary,a[href]")).filter(n => n.getClientRects().length);
            const first = controls[0], last = controls.at(-1);
            if (e.shiftKey && (document.activeElement === first || !rail.contains(document.activeElement))) {
                e.preventDefault();
                last?.focus();
            } else if (!e.shiftKey && (document.activeElement === last || !rail.contains(document.activeElement))) {
                e.preventDefault();
                first?.focus();
            }
        });
        function disclosure(key, label, cls) {
            const details = make("details", cls);
            const summary = make("summary", null, label);
            details.append(summary);
            details.open = expanded.has(key);
            details.addEventListener("toggle", () => {
                if (!details.isConnected) return;
                if (details.open) expanded.add(key); else expanded.delete(key);
            });
            return details;
        }
        const dateText = time => {
            if (!time) return "";
            const date = new Date(time);
            return Number.isFinite(date.getTime()) ? date.toLocaleString(english() ? "en-GB" : "zh-CN", {
                month: "numeric",
                day: "numeric",
                hour: "2-digit",
                minute: "2-digit"
            }) : "";
        };
        function decide(item, trigger) {
            if (decisionDialog?.open) return;
            const dialog = make("dialog", "cw-dialog");
            decisionDialog = dialog;
            dialog.setAttribute("aria-label", tr("查看并决定", "Review decision"));
            const dismiss = button("cw-dialog-close", tr("关闭", "Close"), () => dialog.close());
            const card = actions.decisionCard({
                ...item,
                who: item.who || {},
                options: Array.isArray(item.options) ? item.options : []
            });
            card.id = "current-work-ask-" + item.id;
            dialog.append(dismiss, card);
            document.body.append(dialog);
            card.querySelector(".ask-foot button")?.addEventListener("click", () => {
                dialog.close();
                if (!desktop.matches) setOpen(false);
                document.getElementById("chat-text")?.focus();
            });
            dialog.addEventListener("close", () => {
                dialog.remove();
                decisionDialog = null;
                if (document.activeElement === document.body) (trigger.isConnected ? trigger : close).focus({
                    preventScroll: true
                });
            }, {
                once: true
            });
            dialog.showModal();
        }
        function rowView(row, stage) {
            const item = row.item;
            const rowKey = stage + "/" + row.id;
            const cell = make("article", "cw-row");
            cell.append(make("h4", "priv-mask", row.title));
            if (stage === "decision" && item.why && item.why !== row.title) cell.append(make("p", "cw-why priv-mask", item.why));
            const line = workLine(row, stage, english());
            const meta = make("p", "cw-meta priv-mask");
            if (line.detail) meta.append(make("span", line.blocked ? "cw-detail cw-held" : "cw-detail", line.detail));
            if (line.identity) meta.append(make("span", "cw-by", line.identity));
            if (stage === "done" && dateText(item.at)) meta.append(make("span", "cw-by", dateText(item.at)));
            if (meta.childElementCount) cell.append(meta);
            if (line.percent !== null) {
                const progress = make("progress", "cw-progress priv-mask");
                progress.setAttribute("aria-label", row.title);
                progress.max = 100;
                progress.value = line.percent;
                cell.append(progress);
            }
            const controls = make("div", "cw-actions");
            if (stage === "decision" && item.id && actions?.decisionCard) {
                const choose = button("cw-decide", tr("查看并决定", "Review decision"), () => decide(item, choose));
                choose.dataset.cwFocus = "decide/" + rowKey;
                controls.append(choose);
            } else if (stage !== "idle" && actions?.follow && actions?.writable) {
                const follow = button("cw-follow", tr("在对话中追问", "Ask in chat"), () => {
                    if (!desktop.matches) setOpen(false);
                    actions.follow(item, row.id);
                });
                follow.dataset.cwFocus = "follow/" + rowKey;
                controls.append(follow);
            }
            const evidence = disclosure("record/" + rowKey, tr("状态依据", "Evidence"), "cw-evidence");
            evidence.firstChild.dataset.cwFocus = "record/" + rowKey;
            const facts = make("ul", "priv-mask");
            if (item.identifier) facts.append(make("li", null, item.identifier));
            for (const ev of row.evidence) facts.append(make("li", null, [ word(evidenceNames[ev.source]), ev.ref !== item.identifier ? ev.ref : "", ev.machine, dateText(ev.time), ev.dependencies.join(tr("、", ", ")) ].filter(Boolean).join(" · ")));
            evidence.append(facts);
            if (controls.childElementCount) cell.append(controls);
            cell.append(evidence);
            return cell;
        }
        function groupView(key, rows, hint, count) {
            const primary = primaryGroups.includes(key);
            const name = word(workGroups[key]);
            const group = primary ? make("section", "cw-group cw-" + key) : disclosure("group/" + key, name + (count == null ? "" : " · " + count), "cw-secondary cw-" + key);
            if (primary) {
                const heading = make("h3");
                if (!count) heading.className = "cw-empty";
                heading.append(make("span", "", name), make("span", "cw-count", count == null ? "—" : String(count)));
                group.append(heading);
            } else group.firstChild.dataset.cwFocus = "group/" + key;
            const limit = rowLimit(key);
            for (const row of rows.slice(0, limit)) group.append(rowView(row, key));
            if (rows.length > limit) {
                const more = disclosure("more/" + key, tr("查看其余 ", "Show ") + (rows.length - limit) + tr(" 项", " more"), "cw-more");
                more.firstChild.dataset.cwFocus = "more/" + key;
                for (const row of rows.slice(limit)) more.append(rowView(row, key));
                group.append(more);
            }
            if (hint) group.append(make("p", "cw-hint", hint));
            return group;
        }
        function dispatchLine(model) {
            const labels = {
                enabled: tr("模拟派单", "Simulated dispatch"),
                paused: tr("自动派单已暂停", "Auto-dispatch paused"),
                lastPaused: tr("上次记录为暂停派单，当前状态待确认", "Last reported paused. Current status unknown."),
                unknown: tr("派单状态待确认", "Dispatch status unknown")
            };
            const line = make("div", "cw-dispatch");
            line.dataset.state = model.dispatch;
            line.append(make("strong", "", labels[model.dispatch]));
            if (actions?.openDispatch) {
                const waits = button("cw-waits", tr("查看等待原因", "View delays"), () => {
                    if (!desktop.matches) setOpen(false);
                    actions.openDispatch();
                });
                waits.dataset.cwFocus = "dispatch";
                line.append(waits);
            }
            return line;
        }
        function render() {
            title.textContent = tr("当前工作", "Current work");
            toggle.setAttribute("aria-label", title.textContent);
            close.setAttribute("aria-label", tr("收起当前工作", "Close current work"));
            if (!opened) return;
            const model = classifyWork(view, {
                connected: connected
            });
            const sig = JSON.stringify([ model, english(), !!actions?.writable, !!actions?.openDispatch, !!actions?.decisionCard, ...[ "asks", "doing", "done" ].map(key => Array.isArray(view?.[key])) ]);
            if (sig === signature) return;
            signature = sig;
            const position = body.scrollTop;
            const focused = body.contains(document.activeElement) && document.activeElement.dataset.cwFocus;
            const fragment = document.createDocumentFragment();
            if (!view) fragment.append(make("p", "cw-hint", tr("等待工作记录。", "Waiting for work records."))); else {
                const cov = model.coverage;
                const hasCoverage = Number.isInteger(cov?.checked) && Number.isInteger(cov?.total);
                const stamp = dateText(model.stamp);
                const status = [ !connected ? tr("正在重新连接", "Reconnecting") : !model.fresh ? tr("工作记录待更新", "Awaiting fresh data") : "", stamp ? tr("更新于 ", "Updated ") + stamp : "", hasCoverage ? tr("已核对工位 ", "Seats checked ") + cov.checked + "/" + cov.total : "" ];
                const sample = make("p", "cw-sample");
                status.forEach((text, index) => {
                    if (text) sample.append(make("span", index === 0 ? "cw-sync" : "", text));
                });
                fragment.append(dispatchLine(model), sample);
                for (const key of [ ...primaryGroups, "done", "unknown", "patrol", "idle" ]) {
                    const rows = model.groups[key];
                    const linked = model.linked[key] || 0;
                    let count = rows.length + linked;
                    if (key === "blocked") count = model.blockedTotal;
                    if (key === "review") count = model.reviewTotal;
                    const hints = [];
                    const linkedVisible = linked && linkedWorkVisible(model.groups, key, linked);
                    if (linked) hints.push(linkedVisible ? tr("其中 " + linked + " 项已列在上方。", linked + " listed above.") : tr("其中 " + linked + " 项也列在其他分组。", linked + " also listed under another status."));
                    if (count > rows.length + linked) hints.push(tr("部分工作尚无明细。", "Some details are unavailable."));
                    if (key === "decision" && !Array.isArray(view.asks) || key === "done" && !Array.isArray(view.done)) {
                        count = null;
                        hints.push(tr("等待工作记录。", "Waiting for records."));
                    }
                    if (key === "running") {
                        if (!model.fresh || !Array.isArray(view.doing)) {
                            count = null;
                            hints.push(tr("暂时无法确认哪些任务正在执行。", "Running tasks could not be verified."));
                        } else if (!count) {
                            hints.push(hasCoverage && cov.checked < cov.total ? tr("已核对的工位中暂无执行记录。", "No runs confirmed on the seats checked.") : tr("暂无执行记录。", "No confirmed runs."));
                        }
                    }
                    if (key === "blocked" && count == null) hints.push(tr("暂无阻塞数据。", "Blocker data unavailable."));
                    if (key === "idle" && count) hints.push(tr("空闲仅表示没有在办或排队的任务。", "Idle seats have no running or queued tasks."));
                    if (linkedVisible && !rows.length && count === linked && hints.length === 1) continue;
                    if (count || hints.length) fragment.append(groupView(key, rows, hints.join(tr("", " ")), count));
                }
            }
            body.replaceChildren(fragment);
            body.scrollTop = position;
            if (focused) Array.from(body.querySelectorAll("[data-cw-focus]")).find(n => n.dataset.cwFocus === focused)?.focus({
                preventScroll: true
            });
        }
        setOpen(preference(), false);
        window.ButlerCurrentWork = {
            update(next, handlers) {
                view = next;
                actions = handlers;
                render();
            },
            connection(value) {
                connected = value;
                render();
            },
            language: render
        };
        new MutationObserver(render).observe(document.documentElement, {
            attributes: true,
            attributeFilter: [ "data-ui-lang" ]
        });
        window.addEventListener("offline", () => {
            connected = false;
            render();
        });
        document.addEventListener("visibilitychange", () => {
            if (!document.hidden && opened) render();
        });
        window.setInterval(() => {
            if (opened && view && !document.hidden) render();
        }, 3e4);
        window.dispatchEvent(new Event("butler:current-work-ready"));
        render();
    }
    if (typeof document !== "undefined") mountCurrentWork();
})();

(() => {
    "use strict";
    function runningSample(view, {connected: connected = true, now: now = Date.now()} = {}) {
        const stamp = view?.workStatus?.asOf || view?.workMeta?.taskCoverage?.asOf;
        const age = now - Date.parse(stamp);
        const fresh = connected && view?.workStatus?.stale !== true && age >= -6e4 && age < 3e5;
        const records = Array.isArray(view?.doing) ? view.doing.filter(task => task.state === "running") : null;
        return {
            fresh: fresh,
            records: records,
            stamp: stamp
        };
    }
    function render(view, lang, connected) {
        const grid = document.getElementById("desk-overview");
        if (!grid) return;
        const en = lang === "en";
        const t = (zh, english) => en ? english : zh;
        const asks = Array.isArray(view?.asks) ? view.asks : null;
        const done = Array.isArray(view?.done) ? view.done : null;
        const {fresh: fresh, records: running} = runningSample(view, {
            connected: connected
        });
        const waiting = t("等待工单数据", "Waiting for task data");
        const count = n => n == null ? "—" : t(n + " 项", String(n));
        const doneCount = done?.length >= 20 ? t("至少 20 项", "20 or more") : count(done?.length);
        const cards = [ {
            go: "asks",
            label: t("等你决定", "Needs your decision"),
            value: count(asks?.length),
            detail: asks ? asks[0]?.q || t("暂无待答问题", "No open questions") : waiting
        }, {
            go: "doing",
            label: t("正在做", "In progress"),
            value: count(fresh ? running?.length : null),
            detail: !fresh ? t("执行采样待核对", "Execution sample unconfirmed") : running ? running[0]?.title || t("暂无正在执行的任务", "No running tasks") : waiting
        }, {
            go: "done",
            label: t("48 小时完成", "Completed in 48h"),
            value: doneCount,
            detail: done ? done[0]?.title || t("暂无完成记录", "No completions recorded") : waiting
        } ];
        for (const card of cards) {
            let button = grid.querySelector('[data-desk-go="' + card.go + '"]');
            if (!button) {
                button = document.createElement("button");
                button.type = "button";
                button.className = "desk-focus-item";
                button.dataset.deskGo = card.go;
                for (const [tag, cls] of [ [ "span", "desk-focus-label" ], [ "strong", "desk-focus-value" ], [ "span", "panel-focus-detail priv-mask" ] ]) {
                    const part = document.createElement(tag);
                    part.className = cls;
                    button.append(part);
                }
                grid.append(button);
            }
            const contents = [ card.label, card.value, card.detail ];
            for (let index = 0; index < contents.length; index++) {
                const part = button.children[index];
                if (part.textContent !== contents[index]) part.textContent = contents[index];
            }
        }
    }
    window.ButlerDeskOverview = {
        render: render,
        runningSample: runningSample
    };
})();

"use strict";

(() => {
    const HOME = "butler";
    function normalizeOrder(value) {
        return Array.isArray(value) ? [ ...new Set(value.filter(k => typeof k === "string" && k)) ] : [];
    }
    function orderedTargets(targets, order) {
        const list = targets || [];
        const visible = list;
        const byKey = new Map(visible.map(t => [ t.key, t ]));
        const sorted = [];
        for (const key of normalizeOrder(order)) {
            if (byKey.has(key)) {
                sorted.push(byKey.get(key));
                byKey.delete(key);
            }
        }
        const ordered = [ ...sorted, ...byKey.values() ];
        const home = ordered.findIndex(t => t.key === HOME && t.primary !== false);
        if (home > 0) ordered.unshift(...ordered.splice(home, 1));
        return ordered;
    }
    function tabTargets(targets, order) {
        return orderedTargets(targets, order).filter(t => t.primary !== false);
    }
    function moveTarget(order, key, destination) {
        const next = normalizeOrder(order);
        const from = next.indexOf(key);
        if (from < 0 || key === HOME || !Number.isInteger(destination)) return next;
        next.splice(from, 1);
        const floor = next[0] === HOME ? 1 : 0;
        next.splice(Math.max(floor, Math.min(destination, next.length)), 0, key);
        return next;
    }
    function label(target) {
        if (target?.key === HOME) return document.documentElement.lang === "en" ? "Butler" : "管家";
        return target?.short || target?.name || target?.key || "Butler";
    }
    function speaker(target, msg) {
        const who = typeof msg?.who === "string" ? msg.who : msg?.who?.name || msg?.who?.role;
        if (msg?.from === "peer") return who || "协作主控";
        if (target?.key === HOME && msg?.from === "agent") return label(target);
        return who || label(target);
    }
    window.ButlerSessionTabs = {
        HOME: HOME,
        normalizeOrder: normalizeOrder,
        orderedTargets: orderedTargets,
        tabTargets: tabTargets,
        moveTarget: moveTarget,
        label: label,
        speaker: speaker
    };
})();

"use strict";

const $ = id => document.getElementById(id);

const CACHE_KEY = "butler_v4_snapshot";

const CHANNELS_CACHE_KEY = "butler_v4_channels";

const DIGEST_CACHE_KEY = "butler_v4_digest";

const TOKEN_ANALYTICS_CACHE_KEY = "butler_v4_tok_analytics";

const LAYOUT_KEY = "butler_studio_layout";

const TARGET_ORDER_KEY = "butler_studio_target_order";

const sessionTabs = window.ButlerSessionTabs;

const SEND_MODE_KEY = "butler_v4_send_mode";

const LEGACY_TAB_KEY = "butler_v4_mobile_tab";

const IS_TOUCH = Boolean(window.matchMedia && window.matchMedia("(pointer: coarse)").matches);

const IS_STANDALONE = Boolean(window.matchMedia && window.matchMedia("(display-mode: standalone)").matches || window.navigator.standalone);

const state = {
    view: null,
    etag: "",
    layout: "workspace",
    sendOnEnter: !IS_TOUCH,
    activeTarget: "butler",
    targetOrder: [],
    initialTargetPending: true,
    targetDragKey: "",
    legacyThreadId: null,
    showLegacyTopics: false,
    channelData: null,
    channels: {},
    channelsEtag: "",
    channelsLoadedAt: 0,
    legacyCache: {},
    paneSigs: {},
    scrollMap: {},
    sharedDigestCache: null,
    sharedDigestFetchedAt: 0,
    digestHtmlCache: {
        asOf: "",
        tabs: {}
    },
    secSigs: {},
    deferredDashboardDirty: false,
    idlePrewarmTimer: null,
    saveChTimer: null,
    deferredInstallPrompt: null,
    channelTimer: null,
    liveStreams: {},
    liveTickTimer: null,
    forcedDeliveryMode: "",
    attachmentDrafts: new Map,
    composerDrafts: new Map,
    quote: null,
    briefCard: null,
    showAllCampaigns: false,
    showAllDone: false,
    timelineExpanded: false,
    openQuota: {},
    devices: null,
    lightbox: {
        items: [],
        idx: 0
    },
    artifact: null,
    handoff: null,
    search: {
        open: false,
        q: "",
        hits: [],
        idx: -1
    },
    slash: {
        open: false,
        items: [],
        idx: 0
    },
    cmdk: {
        open: false,
        items: [],
        idx: 0
    },
    tokHub: {
        open: false,
        payload: null,
        fetchedAt: 0,
        range: "30d",
        gran: "day",
        metric: "total",
        stack: "vendor",
        tab: "roi",
        from: "",
        to: "",
        vendor: "",
        project: "",
        machine: "",
        bucket: "",
        projMgrOpen: false
    },
    warroom: {
        activeProject: null,
        sysAllWaits: false,
        data: null,
        fetchedAt: 0
    },
    vault: {
        open: false,
        data: null,
        filter: "all",
        project: ""
    },
    arena: {
        runs: [],
        tabByRun: {},
        open: false
    },
    es: null,
    privacy: false,
    lastRenderedSig: ""
};

function el(tag, attrs = {}, ...kids) {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (v == null || v === false) continue;
        if (k === "class") n.className = v; else if (k === "html") n.innerHTML = v; else if (k.startsWith("on")) n.addEventListener(k.slice(2), v); else n.setAttribute(k, v === true ? "" : v);
    }
    for (const k of kids.flat()) if (k != null && k !== false) n.append(k instanceof Node ? k : document.createTextNode(String(k)));
    return n;
}

const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;"
}[c]));

function toast(msg) {
    const t = $("toast");
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toast.t);
    toast.t = setTimeout(() => t.hidden = true, 3e3);
}

function ago(iso) {
    const d = (Date.now() - Date.parse(iso)) / 1e3;
    if (!isFinite(d)) return "";
    if (d < 60) return "刚刚";
    if (d < 3600) return `${Math.floor(d / 60)} 分钟前`;
    if (d < 86400) return `${Math.floor(d / 3600)} 小时前`;
    return `${Math.floor(d / 86400)} 天前`;
}

function dur(ms) {
    const m = Math.round(ms / 6e4);
    if (m < 1) return "不到 1 分钟";
    if (m < 60) return `${m} 分钟`;
    const h = Math.floor(m / 60), r = m % 60;
    return r ? `${h} 小时 ${r} 分` : `${h} 小时`;
}

function fmtMs(ms) {
    if (ms == null || !isFinite(ms)) return "";
    if (ms < 1e3) return `${Math.round(ms)}ms`;
    const s = ms / 1e3;
    if (s < 60) return `${s.toFixed(1)}s`;
    return `${Math.floor(s / 60)}m${Math.round(s % 60)}s`;
}

function timeText(d) {
    if (d.state === "active_session") return d.since ? `活跃于 ${ago(d.since)}` : "多步推进中";
    const cur = d.state === "running" ? Date.now() - Date.parse(d.since) : 0;
    const t = d.total;
    if (!t || t.rounds <= 1) return d.state === "running" ? `已跑 ${dur(cur)}` : `排队 ${ago(d.since).replace("前", "")}`;
    const head = `累计 ${dur(t.ms)}（${t.rounds} 轮）`;
    return d.state === "running" ? `${head} · 本轮 ${dur(cur)}` : `${head} · 排队中`;
}

function clock(iso) {
    const t = new Date(iso);
    if (isNaN(t)) return "";
    const today = (new Date).toDateString() === t.toDateString();
    const hm = t.toLocaleTimeString("zh-CN", {
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
    });
    return today ? hm : `${t.getMonth() + 1}月${t.getDate()}日 ${hm}`;
}

function dayLabel(iso) {
    const t = new Date(iso), now = new Date;
    const y = new Date(now);
    y.setDate(now.getDate() - 1);
    if (t.toDateString() === now.toDateString()) return "今天";
    if (t.toDateString() === y.toDateString()) return "昨天";
    return `${t.getMonth() + 1}月${t.getDate()}日`;
}

function fmtTok(n) {
    const num = Number(n);
    if (n == null || !isFinite(num)) return "—";
    if (num >= 1e9) return `${(num / 1e9).toFixed(2)}B`;
    if (num >= 1e6) return `${(num / 1e6).toFixed(1)}M`;
    if (num >= 1e3) return `${(num / 1e3).toFixed(0)}K`;
    return String(Math.round(num));
}

function fmtElapsedSec(iso) {
    if (!iso) return "";
    const sec = Math.max(0, Math.floor((Date.now() - Date.parse(iso)) / 1e3));
    if (!isFinite(sec)) return "";
    if (sec < 60) return `${sec}s`;
    const m = Math.floor(sec / 60), s = sec % 60;
    return `${m}分${String(s).padStart(2, "0")}秒`;
}

const whoText = w => w && w.role ? `${w.role}${w.model ? " · " + w.model : ""}` : "";

async function copyText(str, okMsg = "已复制") {
    try {
        await navigator.clipboard.writeText(str);
        toast(okMsg);
    } catch {
        const ta = el("textarea", {
            value: str
        });
        ta.value = str;
        document.body.append(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
        toast(okMsg);
    }
}

async function api(path, opts = {}) {
    const headers = {
        "x-butler": "1",
        ...opts.headers || {}
    };
    let body = opts.body;
    if (body && !(body instanceof Blob) && typeof body !== "string") {
        body = JSON.stringify(body);
        headers["content-type"] = "application/json";
    }
    const r = await fetch(path, {
        method: opts.method || (body ? "POST" : "GET"),
        headers: headers,
        body: body,
        credentials: "same-origin"
    });
    if (r.status === 304) return null;
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || `出错了（${r.status}）`);
    return {
        data: j,
        etag: r.headers.get("etag")
    };
}

function inlineMd(escaped) {
    let s = escaped;
    const codeSpans = [];
    s = s.replace(/`([^`\n]+)`/g, (_, c) => {
        codeSpans.push("<code>" + c + "</code>");
        return `${codeSpans.length - 1}`;
    });
    s = s.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^*\w])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    return s.replace(/\u0001(\d+)\u0001/g, (_, i) => codeSpans[i]);
}

function renderCodeBox(lang, rawCode) {
    const cleanLang = (lang || "").trim().slice(0, 24) || "text";
    const trimmed = rawCode.replace(/\n$/, "");
    let bodyHtml;
    if (cleanLang.toLowerCase() === "diff") {
        bodyHtml = trimmed.split("\n").map(ln => {
            const e = esc(ln);
            if (ln.startsWith("+") && !ln.startsWith("+++")) return `<span class="diff-add">${e}</span>`;
            if (ln.startsWith("-") && !ln.startsWith("---")) return `<span class="diff-del">${e}</span>`;
            return e;
        }).join("\n");
    } else {
        bodyHtml = esc(trimmed);
    }
    return `<div class="code-box"><div class="code-head"><span class="code-lang">${esc(cleanLang)}</span><button class="code-copy" type="button">复制</button></div><pre><code>${bodyHtml}</code></pre></div>`;
}

function splitTableRow(line) {
    const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
    return trimmed.split("|").map(c => c.trim());
}

function isTableSep(line) {
    return /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(line);
}

function measurementReport(headers, rows, sourceTable) {
    if (headers.length !== 2 || rows.length < 3 || rows.length > 120 || !/^(轮次|轮数|样本|次序|轮|run|trial|sample)$/i.test(headers[0])) return sourceTable;
    const seenLabels = new Set, values = [], readings = [];
    let unit;
    for (const row of rows) {
        const match = /^([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(ms|s|秒|毫秒|分钟|min|%|MB|GB|MB\/s|Mbps)$/.exec(row[1] || "");
        if (!match || row.length !== 2 || !row[0] || seenLabels.has(row[0]) || unit && unit !== match[2]) return sourceTable;
        const v = Number(match[1]);
        if (!Number.isFinite(v)) return sourceTable;
        seenLabels.add(row[0]);
        values.push(v);
        readings.push(match[1]);
        unit = match[2];
    }
    const low = Math.min(0, ...values), high = Math.max(0, ...values), span = high - low || 1;
    if (!Number.isFinite(span)) return sourceTable;
    const slots = Math.min(6, values.length);
    const y = v => 90 - (v - low) / span * 80;
    const positions = values.map((v, i) => [ 50 / slots + i / (values.length - 1) * (100 - 100 / slots), y(v) ]);
    const coordinates = positions.map(p => p.map(n => n.toFixed(2)).join(",")).join(" ");
    const keys = values.length <= 6 ? values.map((_, i) => i) : [ 0, Math.floor((values.length - 1) / 2), values.length - 1 ];
    const minWidth = slots * (Math.max(...keys.map(i => readings[i].length)) + 1.25);
    const dots = keys.map(i => `<span class="series-dot" style="left:${positions[i][0]}%;top:${positions[i][1]}%" title="${esc(rows[i].join(" · "))}"></span>`).join("");
    const guides = keys.map(i => `M${positions[i].join(" ")}V100`).join("");
    const axis = keys.map(i => `<span style="--x:${positions[i][0]}%" title="${esc(rows[i].join(" · "))}"><b>${esc(readings[i])}</b><span>${esc(rows[i][0])}</span></span>`).join("");
    const en = /^en\b/i.test(document.documentElement.lang);
    const description = [ headers[1], ...rows.map(r => r.join(" ")) ].join(en ? ", " : "，");
    return `<section class="report-series"><header><h3>${esc(headers[1])}</h3><small>${values.length} ${en ? "samples" : "组测量"} · ${en ? "Unit" : "单位"} <b>${esc(unit)}</b></small></header>\n    <figure role="img" aria-label="${esc(description)}">\n      <div class="series-graph" style="--slots:${slots};min-width:${minWidth}ch" aria-hidden="true">\n        <div class="series-plot">\n          <svg viewBox="0 0 100 100" preserveAspectRatio="none" focusable="false" fill="none">\n            <path class="series-zero" d="M0 ${y(0)}H100" vector-effect="non-scaling-stroke"/>\n            <path class="series-guide" d="${guides}" vector-effect="non-scaling-stroke"/>\n            <polyline points="${coordinates}" vector-effect="non-scaling-stroke" stroke-linejoin="round"/>\n          </svg>${dots}\n        </div>\n        <div class="series-axis">${axis}</div>\n      </div>\n    </figure>\n    <details><summary>${en ? "Source values" : "查看原始数值"}</summary>${sourceTable}</details></section>`;
}

function md(src) {
    let s = String(src || "").replace(/\r/g, "");
    const blocks = [];
    s = s.replace(/```([A-Za-z0-9_+#.-]*)[ \t]*\n([\s\S]*?)```/g, (_, lang, code) => {
        blocks.push(renderCodeBox(lang, code));
        return `\n\0${blocks.length - 1}\0\n`;
    });
    const lines = s.split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
        const line = lines[i];
        const trimmed = line.trim();
        if (!trimmed) {
            i++;
            continue;
        }
        const ph = trimmed.match(/^\u0000(\d+)\u0000$/);
        if (ph) {
            out.push(blocks[Number(ph[1])]);
            i++;
            continue;
        }
        if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
            out.push("<hr>");
            i++;
            continue;
        }
        const hm = line.match(/^(#{1,4})\s+(.+)$/);
        if (hm) {
            const lvl = hm[1].length;
            out.push(`<h${lvl}>${inlineMd(esc(hm[2].trim()))}</h${lvl}>`);
            i++;
            continue;
        }
        if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
            const headers = splitTableRow(line);
            const sepCells = splitTableRow(lines[i + 1]);
            const aligns = sepCells.map(c => c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : "left");
            i += 2;
            const rows = [];
            while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
                rows.push(splitTableRow(lines[i]));
                i++;
            }
            const ths = headers.map((h, idx) => `<th class="ta-${aligns[idx] || "left"}">${inlineMd(esc(h))}</th>`).join("");
            const trs = rows.map(r => `<tr>${headers.map((_, idx) => `<td class="ta-${aligns[idx] || "left"}">${inlineMd(esc(r[idx] || ""))}</td>`).join("")}</tr>`).join("");
            const table = `<div class="md-table-wrap" tabindex="0" role="region" aria-label="数据表"><table class="md-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
            out.push(measurementReport(headers, rows, table));
            continue;
        }
        if (/^\s*>\s?/.test(line)) {
            const qLines = [];
            while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
                qLines.push(lines[i].replace(/^\s*>\s?/, ""));
                i++;
            }
            const alertM = qLines[0].match(/^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$/i);
            if (alertM) {
                const kind = alertM[1].toLowerCase();
                const labels = {
                    note: "说明",
                    tip: "建议",
                    important: "重点",
                    warning: "注意",
                    caution: "警示"
                };
                const bodyLines = [ alertM[2], ...qLines.slice(1) ].filter(x => x.trim() !== "");
                out.push(`<div class="md-alert ${kind}"><div class="md-alert-head">${labels[kind] || alertM[1]}</div><div>${bodyLines.map(x => inlineMd(esc(x))).join("<br>")}</div></div>`);
            } else {
                out.push(`<blockquote>${qLines.map(x => inlineMd(esc(x))).join("<br>")}</blockquote>`);
            }
            continue;
        }
        if (/^\s*[-*]\s+\[( |x|X)\]\s+/.test(line)) {
            const items = [];
            while (i < lines.length && /^\s*[-*]\s+\[( |x|X)\]\s+/.test(lines[i])) {
                const m = lines[i].match(/^\s*[-*]\s+\[( |x|X)\]\s+(.*)$/);
                const done = m[1].toLowerCase() === "x";
                items.push(`<li class="task-item"><span class="task-box ${done ? "done" : ""}">${done ? "☑" : "☐"}</span><span>${inlineMd(esc(m[2]))}</span></li>`);
                i++;
            }
            out.push(`<ul class="md-tasks">${items.join("")}</ul>`);
            continue;
        }
        if (/^\s*[-*•]\s+/.test(line)) {
            const items = [];
            while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
                items.push(`<li>${inlineMd(esc(lines[i].replace(/^\s*[-*•]\s+/, "")))}</li>`);
                i++;
            }
            out.push(`<ul>${items.join("")}</ul>`);
            continue;
        }
        if (/^\s*\d+[.、)]\s+/.test(line)) {
            const items = [];
            while (i < lines.length && /^\s*\d+[.、)]\s+/.test(lines[i])) {
                items.push(`<li>${inlineMd(esc(lines[i].replace(/^\s*\d+[.、)]\s+/, "")))}</li>`);
                i++;
            }
            out.push(`<ol>${items.join("")}</ol>`);
            continue;
        }
        const pLines = [];
        while (i < lines.length && lines[i].trim() && !/^\u0000\d+\u0000$/.test(lines[i].trim()) && !/^(#{1,4}\s+|[-*•]\s+|\d+[.、)]\s+|>\s?|-{3,}$|\*{3,}$)/.test(lines[i]) && !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
            pLines.push(inlineMd(esc(lines[i])));
            i++;
        }
        if (pLines.length) out.push(`<p>${pLines.join("<br>")}</p>`);
    }
    return out.join("").replace(/\u0000(\d+)\u0000/g, (_, idx) => blocks[Number(idx)]);
}

function guessDocTitle(raw, fallback) {
    const m = String(raw || "").match(/^#{1,3}\s+(.+)$/m);
    return m ? m[1].replace(/[*`]/g, "").trim().slice(0, 60) : fallback || "文档审阅";
}

function openArtifact(rawText, kicker = "文档审阅", canAct = true, prebuiltHtml = null) {
    const title = guessDocTitle(rawText, kicker);
    state.artifact = {
        title: title,
        kicker: kicker,
        raw: rawText,
        canAct: canAct
    };
    $("artifact-kicker").textContent = kicker;
    $("artifact-title").textContent = title;
    const body = $("artifact-body");
    body.className = "artifact-body md-body priv-mask";
    body.innerHTML = prebuiltHtml != null ? prebuiltHtml : md(rawText);
    const toc = $("artifact-toc");
    toc.replaceChildren();
    const headings = [ ...body.querySelectorAll("h1, h2, h3") ];
    if (headings.length >= 2) {
        headings.forEach((h, idx) => {
            h.id = `art-h-${idx}`;
            toc.append(el("button", {
                class: "toc-chip",
                type: "button",
                onclick: () => h.scrollIntoView({
                    behavior: "smooth",
                    block: "start"
                })
            }, h.textContent.slice(0, 26)));
        });
        toc.hidden = false;
    } else {
        toc.hidden = true;
    }
    if ($("artifact-tabs")) $("artifact-tabs").hidden = !state.artifact?.memoryPool;
    if ($("artifact-download")) $("artifact-download").hidden = true;
    if ($("artifact-pin")) $("artifact-pin").hidden = true;
    $("artifact-foot").hidden = true;
    $("artifact-drawer").hidden = false;
    document.body.classList.add("has-artifact");
}

function closeArtifact() {
    state.artifact = null;
    if ($("artifact-tabs")) {
        $("artifact-tabs").hidden = true;
        $("artifact-tabs").replaceChildren();
    }
    if ($("artifact-download")) $("artifact-download").hidden = true;
    if ($("artifact-pin")) $("artifact-pin").hidden = true;
    $("artifact-drawer").hidden = true;
    document.body.classList.remove("has-artifact");
}

function isDashboardVisible() {
    return state.layout === "cockpit";
}

function flushDeferredDashboard() {
    if (!state.deferredDashboardDirty || !state.view) return;
    state.deferredDashboardDirty = false;
    renderDashboardPanels(state.view);
}

const DESK_PAGES = {
    workspace: [ "对话", "Chat" ],
    warroom: [ "项目", "Projects" ],
    outcomes: [ "文件与成果", "Files & outcomes" ],
    cockpit: [ "总览", "Overview" ]
};

const deskNavigationMedia = window.matchMedia("(max-width: 819px)");

let deskNavigationOpener = null;

function updateDeskLocation() {
    const label = DESK_PAGES[state.layout] || DESK_PAGES.workspace;
    $("desk-location").textContent = label[document.documentElement.lang === "en" ? 1 : 0];
}

function setDeskNavigation(open, returnFocus = false) {
    const rail = $("workspace-rail");
    const toggle = $("desk-nav-toggle");
    const narrow = deskNavigationMedia.matches;
    const visible = narrow && open;
    const wasVisible = document.body.classList.contains("desk-nav-open");
    if (visible && !wasVisible) deskNavigationOpener = document.activeElement;
    document.body.classList.toggle("desk-nav-open", visible);
    $("desk-nav-scrim").hidden = !visible;
    toggle.setAttribute("aria-expanded", String(visible));
    rail.inert = narrow && !visible;
    for (const pane of document.querySelectorAll("#desk-frame > .top, #main, #tabbar, #pending-logins")) pane.inert = visible;
    if (visible) {
        rail.setAttribute("role", "dialog");
        rail.setAttribute("aria-modal", "true");
        const active = rail.querySelector("[aria-current='page']") || rail.querySelector("button");
        active?.focus({
            preventScroll: true
        });
    } else if (wasVisible) {
        rail.removeAttribute("role");
        rail.removeAttribute("aria-modal");
        if (returnFocus && narrow) (deskNavigationOpener?.isConnected ? deskNavigationOpener : toggle).focus({
            preventScroll: true
        });
        deskNavigationOpener = null;
    }
}

function deskGlyphFor(key) {
    return {
        butler: "bell",
        reed: "cube",
        vale: "loop",
        iris: "wave"
    }[key] || "chat";
}

function deskSessionGlyph(key) {
    const element = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    element.setAttribute("viewBox", "0 0 24 24");
    element.setAttribute("class", "desk-icon panel-session-glyph");
    element.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(element.namespaceURI, "use");
    use.setAttribute("href", "#desk-" + deskGlyphFor(key));
    element.append(use);
    return element;
}

function setLayout(mode, sectionId = "") {
    const next = Object.hasOwn(DESK_PAGES, mode) ? mode : "workspace";
    const changed = state.layout !== next || document.body.dataset.layout !== next;
    state.layout = next;
    document.body.dataset.layout = next;
    updateDeskLocation();
    setDeskNavigation(false);
    const outcomes = $("outcomes-stage");
    outcomes.hidden = next !== "outcomes";
    if (next === "outcomes" && typeof renderOutcomesPage === "function") void renderOutcomesPage();
    if (changed) window.dispatchEvent(new CustomEvent("butler:layout", {
        detail: {
            layout: next
        }
    }));
    if (next === "cockpit") flushDeferredDashboard();
    const wrStage = $("warroom-stage");
    if (wrStage) wrStage.hidden = next !== "warroom";
    for (const b of document.querySelectorAll("[data-layout-btn]")) {
        const current = b.dataset.layoutBtn === next;
        b.classList.toggle("active", current);
        if (current) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
    }
    if (changed) {
        $("main").scrollTop = 0;
        window.scrollTo({
            top: 0,
            behavior: "instant"
        });
    }
    try {
        demoStorage.setItem(LAYOUT_KEY, state.layout);
    } catch {}
    if (next === "warroom") {
        void loadAndRenderWarRoom().then(() => {
            if (sectionId && state.layout === "warroom") revealDeskSection(sectionId);
        });
    } else if (sectionId) {
        revealDeskSection(sectionId);
    } else if (changed && isDeskChatVisible()) {
        requestAnimationFrame(() => {
            restorePaneScroll(activePaneKey(), false);
            markActiveTargetRead();
        });
    }
}

function revealDeskSection(id) {
    requestAnimationFrame(() => {
        const panel = $(id);
        if (!panel) return;
        for (let disclosure = panel.closest("details"); disclosure; disclosure = disclosure.parentElement?.closest("details")) {
            disclosure.open = true;
        }
        panel.tabIndex = -1;
        panel.focus({
            preventScroll: true
        });
        panel.scrollIntoView({
            block: "start"
        });
    });
}

function renderDesk(view, lang = document.documentElement.dataset.uiLang || "zh") {
    window.ButlerDeskOverview.render(view, lang, currentWorkConnected);
    const stamp = $("desk-date");
    const date = view?.at ? new Date(view.at) : null;
    if (!date || !Number.isFinite(date.getTime())) {
        stamp.removeAttribute("datetime");
        stamp.textContent = lang === "en" ? "Waiting for an update" : "等待数据更新";
        return;
    }
    const when = date.toLocaleString(lang === "en" ? "en-GB" : "zh-CN", {
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit"
    });
    const label = lang === "en" ? "Snapshot · " + when : "数据更新于 " + when;
    if (stamp.textContent !== label) stamp.textContent = label;
    stamp.dateTime = date.toISOString();
}

function setPrivacy(on) {
    state.privacy = Boolean(on);
    document.body.classList.toggle("privacy", state.privacy);
    $("privacy-toggle").setAttribute("aria-pressed", String(state.privacy));
    try {
        demoStorage.setItem("butler_privacy", state.privacy ? "1" : "0");
    } catch {}
}

function setSendOnEnter(on) {
    state.sendOnEnter = Boolean(on);
    const btn = $("send-mode-toggle");
    if (btn) btn.textContent = state.sendOnEnter ? "Enter 发送 · Shift+Enter 换行" : "⌘↵ 发送 · Enter 换行";
    try {
        demoStorage.setItem(SEND_MODE_KEY, state.sendOnEnter ? "enter" : "meta");
    } catch {}
}

function readMap() {
    return state.view?.read || {};
}

function isUnread(key, lastId, lastFrom) {
    if (!lastId || lastFrom !== "agent") return false;
    return readMap()[key] !== lastId;
}

function markReadServer(key, lastId) {
    if (!key || !lastId) return;
    if (state.view && state.view.read && state.view.read[key] === lastId) return;
    if (state.view) {
        state.view.read = state.view.read || {};
        state.view.read[key] = lastId;
    }
    updateTargetSelectionUI();
    updateBadges();
    api("/api/read", {
        body: {
            key: key,
            lastId: lastId
        }
    }).catch(() => {});
}

function isDeskChatVisible() {
    return state.layout === "workspace" || state.layout === "cockpit" && matchMedia("(min-width:1180px)").matches;
}

function markActiveTargetRead() {
    if (!isDeskChatVisible() || document.hidden) return;
    const d = state.channelData;
    if (!d || !Array.isArray(d.messages) || !d.messages.length) return;
    const last = d.messages[d.messages.length - 1];
    if (!last || last.from !== "agent") return;
    if (state.activeTarget === "butler" && state.legacyThreadId) {
        markReadServer(`chat:${state.legacyThreadId}`, last.id);
    } else {
        markReadServer(`target:${state.activeTarget}`, last.id);
    }
}

function askInChat(title, contextLine) {
    const row = [ ...state.view.asks, ...state.view.campaigns, ...state.view.doing, ...state.view.done ].find(x => x.title === title || x.q === title);
    if (row?.targetKey && row.targetKey !== state.activeTarget) switchTarget(row.targetKey);
    if (demoEnglish && row) contextLine = [ row.id, title ].join(" · ");
    state.quote = {
        title: title,
        text: contextLine || title
    };
    $("quote-txt").textContent = `引用：${title}`;
    $("quote-chip").hidden = false;
    setLayout("workspace");
    $("chat-text").focus();
}

function clearQuote() {
    state.quote = null;
    $("quote-chip").hidden = true;
}

let currentWorkConnected = false;

function setCurrentWorkConnection(live) {
    const changed = currentWorkConnected !== live;
    currentWorkConnected = live;
    window.ButlerCurrentWork?.connection(live);
    if (changed) syncProjectFreshness();
    if (changed && state.view && isDashboardVisible()) renderDashboardPanels(state.view);
}

function connectSSE() {
    if (state.es) {
        try {
            state.es.close();
        } catch {}
    }
    const es = new EventSource("/api/events");
    state.es = es;
    es.addEventListener("hello", ev => {
        try {
            const d = JSON.parse(ev.data);
            if (state.view) {
                if (d.pendingLogins) state.view.pendingLogins = d.pendingLogins;
                if (d.read) state.view.read = d.read;
                renderTargetBar();
                renderWorkspaceRail();
                updateBadges();
            }
        } catch {}
    });
    es.addEventListener("view", ev => {
        try {
            const d = JSON.parse(ev.data);
            if (d.view) {
                setCurrentWorkConnection(true);
                state.view = d.view;
                chooseInitialTarget(true);
                state.etag = d.etag || "";
                saveCache(d.view);
                render();
            }
        } catch {
            loadView();
        }
    });
    es.addEventListener("read", ev => {
        try {
            const r = JSON.parse(ev.data);
            if (state.view) state.view.read = r;
            renderTargetBar();
            renderWorkspaceRail();
            updateBadges();
        } catch {}
    });
    es.addEventListener("chat", ev => {
        try {
            const d = JSON.parse(ev.data);
            if (d && d.channels && typeof d.channels === "object") {
                for (const [k, ch] of Object.entries(d.channels)) {
                    if (!ch || typeof ch !== "object") continue;
                    state.channels[k] = ch;
                    if (ch.liveStream && ch.liveStream.active) state.liveStreams[k] = ch.liveStream; else if (!ch.typing) delete state.liveStreams[k];
                }
                state.channelsLoadedAt = Date.now();
                saveChannelsCache();
                if (!(state.activeTarget === "butler" && state.legacyThreadId) && d.channels[state.activeTarget]) {
                    state.channelData = state.channels[state.activeTarget];
                    markActiveTargetRead();
                    renderChatHeader();
                    renderMessages(false);
                }
                state.secSigs.rail = "";
                renderWorkspaceRail();
                scheduleIdlePanePrewarm();
                return;
            }
            if (!d.targets || d.targets.includes(state.activeTarget)) loadActiveChannel(false);
        } catch {
            loadActiveChannel(false);
        }
    });
}

function saveCache(view) {
    try {
        demoStorage.setItem(CACHE_KEY, JSON.stringify(view));
    } catch {}
}

function saveChannelsCache() {
    clearTimeout(state.saveChTimer);
    state.saveChTimer = setTimeout(() => {
        try {
            const slim = {};
            for (const [k, ch] of Object.entries(state.channels)) {
                if (!ch || typeof ch !== "object") continue;
                slim[k] = {
                    ...ch,
                    liveStream: null,
                    messages: Array.isArray(ch.messages) ? ch.messages.slice(-45) : []
                };
            }
            demoStorage.setItem(CHANNELS_CACHE_KEY, JSON.stringify(slim));
        } catch {}
    }, 350);
}

function synthesizeFallbackChannel(key) {
    const t = (state.view?.targets || []).find(x => x.key === key);
    const ls = state.liveStreams[key] || null;
    if (!t) {
        return {
            key: key,
            name: key,
            short: key,
            desc: "",
            mode: "agy_relay",
            readonly: false,
            model: "",
            status: "online",
            lastActive: null,
            typing: Boolean(ls?.active),
            progress: ls?.statusText || "",
            startedAt: ls?.startedAt || null,
            liveStream: ls,
            messages: []
        };
    }
    return {
        key: t.key,
        name: t.name,
        short: t.short,
        desc: t.desc,
        mode: t.mode,
        readonly: Boolean(t.readonly),
        machine: t.machine,
        model: ls?.model || t.model || "",
        status: t.status || "online",
        lastActive: t.lastAt || null,
        typing: Boolean(ls?.active || t.typing),
        progress: ls?.statusText || t.progress || "",
        startedAt: ls?.startedAt || t.startedAt || null,
        liveStream: ls,
        messages: []
    };
}

async function loadView() {
    try {
        const r = await api("/api/view", {
            headers: state.etag ? {
                "if-none-match": state.etag
            } : {}
        });
        setCurrentWorkConnection(true);
        if (r) {
            state.view = r.data;
            state.canSetReserve = r.data.canSetReserve === true;
            chooseInitialTarget(true);
            state.etag = r.etag || "";
            saveCache(r.data);
            render();
        } else if (state.view && isDashboardVisible()) renderDashboardPanels(state.view);
    } catch {
        setCurrentWorkConnection(false);
        if (!state.view) $("status").querySelector(".txt").textContent = "连不上";
    }
}

async function loadAllChannels(fresh = false) {
    try {
        const url = fresh ? "/api/channels?fresh=1" : "/api/channels";
        const headers = !fresh && state.channelsEtag ? {
            "if-none-match": state.channelsEtag
        } : {};
        const r = await api(url, {
            headers: headers
        });
        if (!r || !r.data?.channels) return;
        state.channelsEtag = r.etag || "";
        state.channelsLoadedAt = Date.now();
        for (const [k, ch] of Object.entries(r.data.channels)) {
            state.channels[k] = ch;
            if (ch.liveStream && ch.liveStream.active) state.liveStreams[k] = ch.liveStream; else if (!ch.typing) delete state.liveStreams[k];
        }
        saveChannelsCache();
        if (!(state.activeTarget === "butler" && state.legacyThreadId) && state.channels[state.activeTarget]) {
            const hadData = Boolean(state.channelData?.messages?.length);
            state.channelData = state.channels[state.activeTarget];
            markActiveTargetRead();
            renderChatHeader();
            renderMessages(!hadData);
        }
        state.secSigs.rail = "";
        renderWorkspaceRail();
        scheduleIdlePanePrewarm();
    } catch {}
}

function scheduleIdlePanePrewarm() {
    clearTimeout(state.idlePrewarmTimer);
    const keys = Object.keys(state.channels).filter(k => k !== state.activeTarget);
    let idx = 0;
    const step = () => {
        if (idx >= keys.length) return;
        const k = keys[idx++];
        const ch = state.channels[k];
        if (ch && Array.isArray(ch.messages)) {
            renderPaneDom(k, ch);
        }
        state.idlePrewarmTimer = setTimeout(step, 24);
    };
    state.idlePrewarmTimer = setTimeout(step, 60);
}

function renderDashboardPanels(v) {
    renderDesk(v);
    const sigAsks = JSON.stringify(v.asks || []);
    if (state.secSigs.asks !== sigAsks) {
        state.secSigs.asks = sigAsks;
        renderAsks(v.asks || []);
    }
    const sigDoing = `${state.showAllCampaigns}:${currentWorkConnected}:${Math.floor(Date.now() / 3e4)}:${JSON.stringify([ v.doing, v.campaigns, v.counts, v.workMeta, v.workStatus?.asOf, v.workStatus?.stale ])}`;
    if (state.secSigs.doing !== sigDoing) {
        state.secSigs.doing = sigDoing;
        renderDoingAndCampaigns(v.doing || [], v.campaigns || [], v.counts || {}, v.workMeta || null, v.workStatus);
    }
    const sigDone = `${state.showAllDone}:${JSON.stringify(v.done || [])}`;
    if (state.secSigs.done !== sigDone) {
        state.secSigs.done = sigDone;
        renderDone(v.done || []);
    }
    const sigFleet = JSON.stringify(v.fleet || null);
    if (state.secSigs.fleet !== sigFleet) {
        state.secSigs.fleet = sigFleet;
        renderFleet(v.fleet);
    }
    const sigQuota = JSON.stringify([ v.health?.quota, v.health?.reserve, state.canSetReserve ]);
    if (state.secSigs.quota !== sigQuota) {
        state.secSigs.quota = sigQuota;
        if (v.health?.quota) state.arena.quota = v.health.quota;
        renderQuota(v.health.quota);
    }
    const sigTokens = JSON.stringify(v.tokens || null);
    if (state.secSigs.tokens !== sigTokens) {
        state.secSigs.tokens = sigTokens;
        renderTokenReport(v.tokens);
    }
    const sigHealth = `${v.at || ""}:${JSON.stringify(v.health?.channels || [])}`;
    if (state.secSigs.health !== sigHealth) {
        state.secSigs.health = sigHealth;
        renderHealth(v.health, v.at);
    }
}

function updateCurrentWork() {
    const targets = (state.view?.targets || []).filter(target => !target.readonly);
    window.ButlerCurrentWork?.update(state.view, {
        writable: targets.length > 0,
        decisionCard: askCard,
        openDispatch() {
            setLayout("warroom");
        },
        follow(item, id) {
            const target = targets.find(t => t.key === item.targetKey) || targets.find(t => t.key === state.activeTarget) || targets.find(t => t.key === "butler") || targets[0];
            if (!target) return;
            if (target.key !== state.activeTarget || state.legacyThreadId) switchTarget(target.key);
            askInChat(item.title || item.q, "关于「" + (item.title || item.q) + "」〔" + id + "〕");
        }
    });
}

window.addEventListener("butler:current-work-ready", () => {
    window.ButlerCurrentWork.connection(currentWorkConnected);
    updateCurrentWork();
});

function render() {
    const v = state.view;
    if (!v) return;
    updateCurrentWork();
    const lv = v.health.level;
    $("status").querySelector(".dot").className = `dot ${lv}`;
    $("status").querySelector(".txt").textContent = lv === "ok" ? "服务状态" : lv === "act" ? "服务需处理" : "服务提醒";
    if (isDashboardVisible()) {
        state.deferredDashboardDirty = false;
        renderDashboardPanels(v);
    } else {
        state.deferredDashboardDirty = true;
        const idle = window.requestIdleCallback || (fn => setTimeout(fn, 180));
        idle(() => {
            if (state.deferredDashboardDirty && state.view) flushDeferredDashboard();
        });
    }
    renderTargetBar();
    renderWorkspaceRail();
    updateBadges();
    if (!state.channelData) {
        state.channelData = state.channels[state.activeTarget] || synthesizeFallbackChannel(state.activeTarget);
        renderChatHeader();
        renderMessages(true);
    }
}

function updateBadges() {
    const v = state.view;
    if (!v) return;
    const askN = (v.asks || []).length;
    const bw = $("badge-work");
    bw.hidden = !askN;
    bw.textContent = askN > 9 ? "9+" : String(askN);
    const unreadTargets = (v.targets || []).filter(t => isUnread(`target:${t.key}`, t.lastId, t.lastFrom)).length;
    const unreadButler = (v.chats || []).filter(c => c.last && isUnread(`chat:${c.id}`, c.last.id, c.last.from)).length;
    const chatN = Math.max(unreadTargets, unreadButler);
    const bc = $("badge-chat");
    bc.hidden = !chatN;
    bc.textContent = chatN > 9 ? "9+" : String(chatN);
}

function chooseInitialTarget(live) {
    if (!state.initialTargetPending || location.hash.startsWith("#chat-")) return;
    const first = sessionTabs.tabTargets(state.view?.targets, state.targetOrder)[0];
    if (!first) return;
    if (live) {
        state.initialTargetPending = false;
        if (first.key !== state.activeTarget) switchTarget(first.key);
    } else {
        state.activeTarget = first.key;
    }
}

function updateTargetSelectionUI() {
    const cur = !state.legacyThreadId ? state.activeTarget : "";
    document.querySelectorAll("#rail-targets .rail-item").forEach(btn => {
        const k = btn.dataset.targetKey;
        btn.classList.toggle("active", k === cur);
        btn.setAttribute("aria-pressed", String(k === cur));
        const t = (state.view?.targets || []).find(x => x.key === k);
        const dot = btn.querySelector(".unread-dot");
        if (t && dot && !isUnread(`target:${k}`, t.lastId, t.lastFrom)) dot.remove();
    });
    document.querySelectorAll("#target-bar .target-pill").forEach(btn => {
        const k = btn.dataset.targetKey;
        btn.classList.toggle("active", k === cur);
        btn.setAttribute("aria-pressed", String(k === cur));
        const t = (state.view?.targets || []).find(x => x.key === k);
        const dot = btn.querySelector(".unread-dot");
        if (t && dot && !isUnread(`target:${k}`, t.lastId, t.lastFrom)) dot.remove();
    });
    const sel = document.querySelector("#target-bar .target-more");
    if (sel) {
        const isExtra = [ ...sel.options ].some(o => o.value && o.value === cur);
        sel.classList.toggle("active", isExtra);
        sel.value = isExtra ? cur : "";
    }
}

function railPreview(row) {
    return row.preview || "";
}

function renderWorkspaceRail() {
    const v = state.view;
    if (!v) return;
    const listEl = $("rail-targets");
    if (!listEl) return;
    const railSig = JSON.stringify([ state.activeTarget, state.legacyThreadId, state.timelineExpanded, state.targetOrder, v.read, v.targets, Object.keys(state.liveStreams).map(k => [ k, state.liveStreams[k]?.statusText, state.liveStreams[k]?.active ]), v.sharedDigestMeta, v.sharedCoverage, (v.sharedTimeline || []).slice(-24), v.sharedTimeline?.length, (v.asks || []).length, v.fleet?.machines?.map(m => m.status), v.tokens?.todayTotal ]);
    if (state.secSigs.rail === railSig) return;
    state.secSigs.rail = railSig;
    listEl.replaceChildren();
    $("rail-online-meta").textContent = String((v.targets || []).length);
    let pIdx = 0;
    for (const t of sessionTabs.orderedTargets(v.targets, state.targetOrder)) {
        const ls = state.liveStreams[t.key];
        const isLive = Boolean(ls?.active || t.typing);
        const unread = isUnread(`target:${t.key}`, t.lastId, t.lastFrom);
        const active = state.activeTarget === t.key && !state.legacyThreadId;
        const prevTxt = railPreview(t, ls);
        const modelLine = String(ls?.model || t.model || t.desc || "");
        const compactModel = modelLine;
        const kbdIdx = t.primary !== false && pIdx < 5 ? ++pIdx : 0;
        listEl.append(el("button", {
            class: `rail-item ${active ? "active" : ""}`,
            "data-target-key": t.key,
            type: "button",
            title: kbdIdx ? `${sessionTabs.label(t)}（快捷键 Alt+${kbdIdx}）` : sessionTabs.label(t),
            onclick: () => {
                setLayout("workspace");
                switchTarget(t.key);
            }
        }, el("div", {
            class: "rail-item-top"
        }, el("span", {
            class: "rail-mark"
        }, deskSessionGlyph(t.key), el("span", {
            class: `dot ${isLive ? "online" : t.status || "offline"}`
        })), el("span", {
            class: "rail-item-name"
        }, sessionTabs.label(t)), unread ? el("span", {
            class: "unread-dot"
        }) : null, kbdIdx ? el("span", {
            class: "rail-item-kbd"
        }, `⌥${kbdIdx}`) : null, el("span", {
            class: "rail-item-time"
        }, isLive ? "运行中" : t.lastAt ? ago(t.lastAt) : "")), el("div", {
            class: "rail-item-model",
            title: modelLine
        }, compactModel || modelLine), prevTxt ? el("div", {
            class: `rail-item-prev priv-mask ${isLive ? "is-live" : ""}`
        }, prevTxt) : null));
    }
    const cov = v.sharedCoverage || {};
    const dgm = v.sharedDigestMeta || {};
    const chatCnt = cov.totalChats || dgm.totalChats || 0;
    const tlTitle = $("rail-timeline-title");
    if (tlTitle) {
        tlTitle.textContent = chatCnt ? `会话动态（${chatCnt} 路）` : "会话动态";
    }
    const tlBox = $("rail-timeline");
    tlBox.replaceChildren();
    tlBox.classList.toggle("is-expanded", state.timelineExpanded);
    const items = (v.sharedTimeline || []).slice().reverse();
    const shown = state.timelineExpanded ? items.slice(0, 24) : items.slice(0, 6);
    if (!shown.length) {
        tlBox.append(el("p", {
            class: "empty"
        }, "等待会话动态同步…"));
    } else {
        for (const it of shown) {
            const snippet = railPreview({
                preview: it.text
            });
            if (!snippet) continue;
            tlBox.append(el("button", {
                class: "tl-item",
                type: "button",
                title: "点击引用这条跨主控动态到输入框",
                onclick: () => askInChat(`[${it.slug}] ${it.who}`, `同步自全主控时间线 [${it.slug} · ${clock(it.ts)} · ${it.who}]：${snippet}`)
            }, el("div", {
                class: "tl-meta"
            }, el("span", {
                class: "tl-slug"
            }, `${it.slug} · ${it.who}`), el("span", {}, clock(it.ts))), el("div", {
                class: "tl-txt"
            }, snippet)));
        }
    }
    $("rail-timeline-toggle").textContent = state.timelineExpanded ? "显示较少" : `查看更多 (${items.length})`;
    $("rail-asks-n").textContent = String((v.asks || []).length);
    const machines = v.fleet?.machines || [];
    const onN = machines.filter(m => m.status === "online" || m.status === "idle").length;
    $("rail-fleet-n").textContent = machines.length ? `${onN}/${machines.length}` : "—";
    $("rail-tok-n").textContent = v.tokens?.todayTotal != null ? `今日 ${fmtTok(v.tokens.todayTotal)}` : "";
}

function renderAsks(asks) {
    $("asks-count").textContent = asks.length || "";
    const box = $("asks");
    const keep = new Set(asks.map(a => a.id));
    for (const n of [ ...box.children ]) if (!keep.has(n.dataset.id) || !n.classList.contains("busy")) n.remove();
    const decision = state.view.decision;
    if (!asks.length && decision) {
        $("asks-block").querySelector("h2").firstChild.textContent = tr("决定进展", "Decision update");
        box.replaceChildren(el("article", {class: "ask decision-result", role: "status"},
            el("p", {class: "decision-label"}, tr("已选规则 · ", "Rule selected · ") + decision.rule),
            el("p", {class: "q"}, tr("等待 Windows 实测", "Waiting for a Windows test")),
            el("p", {class: "why"}, tr("下一步，用这两张照片测试导入，核对两张原图。拿到结果前，这项工作仍未完成。",
                "Next, test the import and check both originals. This task stays open until the results are in.")),
            photoPair(decision.photos),
            el("div", {class: "decision-actions"},
                el("a", {class: "primary", href: "#project-daybook"}, tr("查看项目", "View project")),
                el("button", {class: "ghost", type: "button", onclick: () => window.location.reload()}, tr("重新体验", "Replay demo")))));
        $("asks-block").scrollIntoView({block: "nearest"});
        return;
    }
    if (!asks.length) {
        box.replaceChildren(el("p", {
            class: "empty"
        }, "现在没有要你拍板的事。"));
        return;
    }
    [ ...box.querySelectorAll(".empty") ].forEach(n => n.remove());
    for (const a of asks) {
        if (box.querySelector(`[data-id="${a.id}"]`)) continue;
        box.append(askCard(a));
    }
}

function photoPair(photos) {
    const photo = ({scene, label, name}) => el("div", {class: "photo-sample"},
        el("span", {class: "landscape " + scene, "aria-hidden": true}),
        el("div", {}, label, el("strong", {}, name)));
    return el("div", {class: "photo-pair"}, photos.map(photo));
}

function askCard(a) {
    const card = el("article", {
        class: "ask",
        "data-id": a.id,
        id: `ask-${a.id}`
    });
    const confirm = el("div", {
        class: "confirm",
        hidden: true
    });
    const note = el("textarea", {
        rows: 2,
        placeholder: "补充说明（可不写）",
        maxlength: 4e3
    });
    let choice = "";
    const go = el("button", {
        class: "primary",
        type: "button"
    }, "确定");
    const cancel = el("button", {
        class: "ghost",
        type: "button"
    }, "取消");
    const reset = () => {
        choice = "";
        confirm.hidden = true;
        card.classList.remove("busy");
        card.querySelectorAll(".opt").forEach(o => o.classList.remove("chosen"));
    };
    cancel.onclick = reset;
    go.onclick = async () => {
        go.disabled = true;
        try {
            await api(`/api/asks/${a.id}`, {
                body: {
                    choice: choice,
                    text: note.value
                }
            });
            card.closest("dialog")?.close();
            state.warroom.fetchedAt = 0;
            if (state.layout === "warroom") await loadAndRenderWarRoom(true);
            toast(tr("选择仅在本页生效，未发送给团队。", "Choice applied to this demo only. Nothing was sent."));
        } catch (e) {
            toast(e.message);
            go.disabled = false;
        }
    };
    const pick = (opt, btn) => {
        choice = opt;
        card.classList.add("busy");
        card.querySelectorAll(".opt").forEach(o => o.classList.remove("chosen"));
        btn?.classList.add("chosen");
        confirm.hidden = false;
        go.textContent = opt ? `确定：${opt}` : "发送";
        note.placeholder = opt ? "想补充的话（可不写）" : "说说你的想法";
        if (!opt) note.focus();
        confirm.scrollIntoView({block: "nearest"});
    };
    const opts = el("div", {
        class: "options"
    });
    a.options.forEach((o, i) => {
        const b = el("button", {
            class: "opt",
            type: "button"
        }, el("span", {}, o), i === a.recommend ? el("span", {
            class: "tag"
        }, "推荐") : null);
        b.onclick = () => pick(o, b);
        opts.append(b);
    });
    const other = el("button", {
        class: "opt",
        type: "button"
    }, el("span", {}, a.options.length ? "我有别的想法…" : "写下你的决定…"));
    other.onclick = () => pick("", other);
    opts.append(other);
    confirm.append(note, el("div", {
        class: "row"
    }, cancel, go));
    if (a.example) card.append(el("p", {class: "decision-label"}, a.example.project + "  /  " + a.id));
    card.append(el("p", {
        class: "q"
    }, a.q), a.example ? photoPair(a.example.photos) : null, a.why ? el("p", {
        class: "why"
    }, a.why) : null, el("div", {
        class: "ask-foot"
    }, el("p", {
        class: "meta"
    }, `${whoText(a.who)}${a.who.role ? " · " : ""}${ago(a.since)}提出`), el("button", {
        class: "mini-btn",
        type: "button",
        onclick: () => askInChat(a.q, `关于待拍板项「${a.q}」${a.identifier ? `（${a.identifier}）` : ""}：`)
    }, "追问")), opts, confirm);
    return card;
}

function formatWorkEstimate(est) {
    if (!est) return {
        text: "",
        badge: "",
        badgeTone: ""
    };
    const h = est.health || "running";
    if (h === "waiting_boss") return {
        text: "",
        badge: "等你确认",
        badgeTone: "warn"
    };
    if (h === "standing") return {
        text: "",
        badge: "定时值守",
        badgeTone: ""
    };
    if (h === "stalled") return {
        text: "",
        badge: "疑似卡住",
        badgeTone: "bad"
    };
    let rangeTxt = "";
    const now = Date.now();
    if (est.etaHighAtMs && isFinite(est.etaHighAtMs)) {
        const remHigh = Math.round((est.etaHighAtMs - now) / 6e4);
        const remLow = est.etaLowAtMs && isFinite(est.etaLowAtMs) ? Math.max(1, Math.round((est.etaLowAtMs - now) / 6e4)) : null;
        if (remHigh <= 1) {
            rangeTxt = "即将收尾";
        } else if (remLow && remLow < remHigh) {
            rangeTxt = `预计还需 ${remLow}–${remHigh} 分钟`;
        } else {
            rangeTxt = `预计还需约 ${Math.max(2, remHigh)} 分钟`;
        }
    } else if (est.etaMinHigh) {
        rangeTxt = est.etaMinLow && est.etaMinLow < est.etaMinHigh ? `预计还需 ${est.etaMinLow}–${est.etaMinHigh} 分钟` : `预计还需约 ${est.etaMinHigh} 分钟`;
    }
    if (h === "waiting_external") return {
        text: rangeTxt,
        badge: "等外部/锁",
        badgeTone: "warn"
    };
    if (h === "in_review") return {
        text: rangeTxt,
        badge: "待验收",
        badgeTone: "info"
    };
    return {
        text: rangeTxt,
        badge: "",
        badgeTone: ""
    };
}

function shortEstimatorModel(rawModel) {
    const s = String(rawModel || "");
    if (!s) return "";
    if (/hydrogen/i.test(s)) return "Hydrogen";
    if (/medium|codex/i.test(s)) return "Medium";
    return s.split(/\s+/)[0].slice(0, 18);
}

function renderDoingAndCampaigns(doing, campaigns, counts, workMeta = null, workStatus) {
    const {fresh: fresh, records: records} = window.ButlerDeskOverview.runningSample({
        doing: doing,
        workMeta: workMeta,
        workStatus: workStatus
    }, {
        connected: currentWorkConnected
    });
    doing = records || [];
    const doingIds = new Set(doing.map(d => d.id));
    const doingIdents = new Set(doing.map(d => d.identifier).filter(Boolean));
    const extra = campaigns.filter(c => !doingIds.has(c.id) && !(c.identifier && doingIdents.has(c.identifier)));
    $("doing-count").textContent = fresh ? String(doing.length) : "待核对";
    const metaEl = $("doing-meta");
    if (metaEl) {
        const cov = workMeta?.taskCoverage;
        const parts = [];
        if (!fresh) parts.push("上次采样");
        if (cov) parts.push(`${cov.checked}/${cov.total} 工位${cov.checked < cov.total ? " · 数据不全" : "已核对"}`);
        if (workMeta?.asOf) parts.push(`${shortEstimatorModel(workMeta.model) || "轻量模型"} 预估`);
        metaEl.textContent = parts.join(" · ");
    }
    const ul = $("doing");
    ul.replaceChildren();
    if (!fresh) ul.append(el("li", {
        class: "empty"
    }, "执行数据尚未核对，下列为上次采样记录，不计入正在做。")); else if (!doing.length) ul.append(el("li", {
        class: "empty"
    }, "当前没有正在执行的实时任务。"));
    for (const d of doing) {
        const p = d.progress || {
            pct: 0,
            label: ""
        };
        const estInfo = formatWorkEstimate(d.estimate);
        const fill = el("i");
        fill.style.width = `${Math.max(4, p.pct)}%`;
        const stateTitle = fresh ? "模拟执行中" : "上次采样，待核对";
        const onAsk = () => {
            if (d.targetKey) switchTarget(d.targetKey);
            askInChat(d.title, `关于正在做的「${d.title}」${d.identifier ? `（${d.identifier}）` : ""}：`);
        };
        ul.append(el("li", {}, el("span", {
            class: `state ${fresh ? d.state : "unconfirmed"}`,
            title: stateTitle
        }), el("div", {
            class: "work-ttl-wrap"
        }, el("span", {
            class: "ttl"
        }, d.title), estInfo.badge ? el("span", {
            class: `work-badge ${estInfo.badgeTone}`
        }, estInfo.badge) : null), el("button", {
            class: "mini-btn",
            type: "button",
            onclick: onAsk
        }, "追问"), el("div", {
            class: "prog",
            title: p.exact ? "按实际完成项计算" : d.estimate ? "轻量模型按实时进展估算" : "按当前阶段估算"
        }, el("div", {
            class: "bar"
        }, fill), el("span", {
            class: "pct"
        }, `${p.exact ? "" : "约 "}${p.pct}%`)), el("span", {
            class: "by"
        }, [ d.machineName, p.label, estInfo.text, whoText(d.who), timeText(d) ].filter(Boolean).join(" · ")), d.parent && d.parent.pct != null ? el("span", {
            class: "by"
        }, `所属主线「${d.parent.title}」· ${d.parent.pct}%（${d.parent.label}）`) : null));
    }
    const cbox = $("campaigns");
    cbox.replaceChildren();
    const campTitle = $("campaigns-title");
    if (campTitle) {
        campTitle.hidden = !extra.length;
        campTitle.textContent = `主线与待办 · ${extra.length} 项（未计入正在做）`;
    }
    const CAMP_LIMIT = 8;
    const allCamp = Boolean(state.showAllCampaigns);
    const visibleCamps = allCamp ? extra : extra.slice(0, CAMP_LIMIT);
    for (const c of visibleCamps) {
        const estInfo = c.queued ? {
            text: "",
            badge: "",
            badgeTone: ""
        } : formatWorkEstimate(c.estimate);
        const stText = c.status === "blocked" ? tr("待决定", "Decision needed") : c.queued ? "排队中" : c.status === "in_review" ? "待验收" : c.status === "standing" ? "定时值守" : estInfo.badge || "待推进";
        const stCls = c.queued ? "standing" : c.status === "standing" ? "standing" : estInfo.badgeTone ? `tone-${estInfo.badgeTone}` : "standing";
        const onCampAsk = () => {
            if (c.targetKey) switchTarget(c.targetKey);
            askInChat(c.title, `关于主线「${c.title}」${c.identifier ? `（${c.identifier}）` : ""}：`);
        };
        cbox.append(el("div", {
            class: "camp-card"
        }, el("div", {
            class: "camp-top"
        }, el("span", {
            class: "camp-ttl"
        }, c.title), el("span", {
            class: `camp-tag ${stCls}`
        }, stText)), el("div", {
            class: "row"
        }, el("span", {
            class: "note"
        }, [ whoText(c.who), c.progress?.exact ? c.progress.label : "", ago(c.updatedAt) ].filter(Boolean).join(" · ")), el("button", {
            class: "mini-btn",
            type: "button",
            onclick: onCampAsk
        }, "追问")), skipDemo(c.images)));
    }
    if (extra.length > CAMP_LIMIT) {
        cbox.append(el("button", {
            class: "link",
            type: "button",
            onclick: () => {
                state.showAllCampaigns = !allCamp;
                state.secSigs.doing = "";
                renderDoingAndCampaigns(doing, campaigns, counts, workMeta, workStatus);
            }
        }, allCamp ? "收起" : `展开全部 ${extra.length} 项推进主线`));
    }
    const parts = [];
    if (counts.todo) parts.push(`${counts.todo} 项待开始`);
    if (counts.review) parts.push(`${counts.review} 项验收中`);
    if (counts.blocked) parts.push(`${counts.blocked} 项等外部条件`);
    if (counts.backlog) parts.push(`${counts.backlog} 项暂缓`);
    $("queue-note").textContent = parts.length ? `队列概览：${parts.join(" · ")}` : "";
}

function renderDone(done) {
    $("done-count").textContent = done.length || "";
    const dn = $("done");
    dn.replaceChildren();
    if (!done.length) {
        dn.append(el("p", {
            class: "empty"
        }, "最近 48 小时暂无新完成项。"));
        return;
    }
    let last = "", list = null;
    const LIMIT = 6, all = state.showAllDone;
    for (const d of all ? done : done.slice(0, LIMIT)) {
        const lab = dayLabel(d.at);
        if (lab !== last) {
            dn.append(el("div", {
                class: "day"
            }, lab));
            list = el("ul", {
                class: "list done"
            });
            dn.append(list);
            last = lab;
        }
        list.append(el("li", {}, el("span", {
            class: "state"
        }), el("span", {
            class: "ttl"
        }, d.title), el("button", {
            class: "mini-btn",
            type: "button",
            onclick: () => askInChat(d.title, `关于刚完成的「${d.title}」：`)
        }, "追问"), el("span", {
            class: "by"
        }, `${d.who.role || ""}${d.who.role ? " · " : ""}${clock(d.at)}`), skipDemo(d.images)));
    }
    if (done.length > LIMIT) {
        dn.append(el("button", {
            class: "link",
            type: "button",
            onclick: () => {
                state.showAllDone = !all;
                state.secSigs.done = "";
                renderDone(done);
            }
        }, all ? "收起" : `展开全部 ${done.length} 件`));
    }
}

function renderFleet(fleet) {
    const box = $("fleet");
    box.replaceChildren();
    const list = fleet?.machines || [];
    const onlineN = list.filter(m => m.status === "online" || m.status === "idle").length;
    $("fleet-count").textContent = list.length ? `${onlineN}/${list.length}` : "";
    $("fleet-asof").textContent = fleet?.asOf ? ago(fleet.asOf) : "等待本机同步";
    for (const m of list) {
        const st = m.status || "unknown";
        box.append(el("div", {
            class: `fleet-tile ${st}`,
            title: `${m.name} · ${m.role || ""}\n${m.note || ""}`
        }, el("div", {
            class: "fleet-top"
        }, el("span", {
            class: `dot ${st}`
        }), el("span", {
            class: "fleet-name"
        }, m.name)), el("div", {
            class: "fleet-meta"
        }, m.role || m.os || ""), el("div", {
            class: "fleet-note"
        }, m.note || (st === "online" ? "在线" : st === "offline" ? "离线" : "等待同步"))));
    }
}

function quotaTone(ch) {
    if (ch.level === "exhausted" || ch.level === "error" || ch.level === "gate") return "exhausted";
    if (ch.level === "fast" || ch.level === "overspeed") return "fast";
    if (ch.level === "underuse") return "underuse";
    return "ok";
}

function buildTrack(usedPct, tone, pacePct) {
    const fill = el("i", {
        class: `qfill ${tone}`
    });
    fill.style.width = `${Math.max(0, Math.min(100, usedPct))}%`;
    let pace = null;
    if (pacePct != null && isFinite(pacePct) && pacePct > 0 && pacePct < 100) {
        pace = el("span", {
            class: "qpace",
            title: `当前周期已过约 ${Math.round(pacePct)}%`
        });
        pace.style.left = `${Math.max(1, Math.min(99, pacePct))}%`;
    }
    return el("div", {
        class: "qtrack"
    }, fill, pace);
}

function bindQuotaDetails(node, key) {
    node.dataset.key = key;
    if (state.openQuota[key]) node.open = true;
    node.addEventListener("toggle", () => {
        state.openQuota[key] = node.open;
    });
}

function subscriptionInfo() {
    return null;
}

function subscriptionTier(ch) {
    return subscriptionInfo(ch)?.tier || null;
}

function quotaRight(ch, used, showPercent = true) {
    const info = subscriptionInfo(ch);
    return el("div", {
        class: "qpct",
        style: "display:flex; min-width:0; flex-wrap:wrap; align-items:baseline; justify-content:flex-end; gap:3px 6px; white-space:normal; text-align:right;"
    }, info ? el("span", {
        class: "qsub",
        title: info.note,
        style: "margin:0; overflow-wrap:anywhere;"
    }, info.tier) : null, info ? el("span", {
        class: "qsub",
        title: info.note,
        style: "margin:0; overflow-wrap:anywhere;"
    }, info.money) : null, showPercent ? el("span", {
        style: "white-space:nowrap;"
    }, used == null ? "—" : `${Math.round(Math.max(0, Math.min(100, used)))}%`) : null);
}

function quotaRow(ch) {
    const used = ch.used_pct;
    const login = null;
    const detail = ch.detail || "";
    const reset = ch.reset && !detail.includes("重置") ? String(ch.group || "").includes("每月") ? ` · 下次 ${ch.reset}` : ` · 重置 ${ch.reset}` : "";
    const paceTxt = ch.pace_pct != null ? ` / 进度 ${Math.round(ch.pace_pct)}%` : "";
    const row = el("div", {
        class: "qrow"
    }, el("div", {
        class: "qtop"
    }, el("div", {
        class: "qname"
    }, ch.name, ch.group ? el("span", {
        class: "qsub"
    }, ` · ${ch.group}`) : null, login ? el("span", {
        class: `login ${login[1]}`
    }, login[0]) : null), quotaRight(ch, used)), used == null ? null : buildTrack(used, quotaTone(ch), ch.pace_pct), detail || reset || paceTxt ? el("div", {
        class: "qsub"
    }, `${detail}${reset}${paceTxt && !detail.includes("周期过去") ? ` · 时间${paceTxt.slice(3)}` : ""}`) : null);
    if (Array.isArray(ch.items) && ch.items.length) {
        const box = el("div");
        for (const item of ch.items) box.append(quotaRow(item));
        const details = el("details", {
            class: "qitems"
        }, el("summary", {}, "各池详情"), box);
        row.append(details);
        bindQuotaDetails(details, `${ch.id || ch.name}-items`);
    }
    return row;
}

function limitingQuota(items) {
    const known = items.filter(it => it.used_pct != null && Number.isFinite(Number(it.used_pct)));
    return known.reduce((worst, it) => !worst || Number(it.used_pct) > Number(worst.used_pct) ? it : worst, null);
}

function renderQuota(quota) {
    const box = $("quota");
    box.replaceChildren();
    if (!quota || !quota.rows || !quota.rows.length) {
        box.append(el("p", {
            class: "empty"
        }, "暂未收到额度数据。"));
        $("quota-asof").textContent = "";
        return;
    }
    for (const ch of quota.rows) box.append(quotaRow(ch));
    $("quota-asof").textContent = quota.asOf ? `更新于 ${quota.asOf}` : "";
}

function renderTokenReport(tok) {
    const box = $("token-report");
    box.replaceChildren();
    if (!tok) {
        box.append(el("p", {
            class: "empty"
        }, "等待本机汇总同步…"));
        return;
    }
    $("token-asof").textContent = tok.asOf ? ago(tok.asOf) : "";
    const gh = tok.github || {};
    const ghVal = gh.usedUsd != null ? `$${gh.usedUsd} / $${gh.budgetUsd || 50}` : "—";
    const ghSub = gh.note || (gh.selfHostedRuns != null ? `演示 ${gh.selfHostedRuns} 次` : "GitHub Actions 本月");
    const todaySub = tok.todayOutput != null ? `输出 ${fmtTok(tok.todayOutput)} · 缓存 ${fmtTok(tok.todayCacheRead)}` : "各端实时汇总";
    box.append(el("div", {
        class: "tok-stats"
    }, el("div", {
        class: "tok-stat"
    }, el("div", {
        class: "tok-stat-lbl"
    }, "今日消耗"), el("div", {
        class: "tok-stat-val"
    }, fmtTok(tok.todayTotal)), el("div", {
        class: "tok-stat-sub"
    }, todaySub)), el("div", {
        class: "tok-stat"
    }, el("div", {
        class: "tok-stat-lbl"
    }, "近 7 天"), el("div", {
        class: "tok-stat-val"
    }, fmtTok(tok.weekTotal)), el("div", {
        class: "tok-stat-sub"
    }, "演示数据")), el("div", {
        class: "tok-stat"
    }, el("div", {
        class: "tok-stat-lbl"
    }, "Actions 本月"), el("div", {
        class: "tok-stat-val"
    }, ghVal), el("div", {
        class: "tok-stat-sub"
    }, ghSub))));
    if (tok.byPlatform && tok.byPlatform.length) {
        const maxVal = Math.max(...tok.byPlatform.map(p => Number(p.tokens || 0)), 1);
        const bars = el("div", {
            class: "tok-bars"
        });
        for (const p of tok.byPlatform.slice(0, 5)) {
            const pct = Math.max(3, Math.round(Number(p.tokens || 0) / maxVal * 100));
            const fill = el("i", {
                class: `tok-fill ${String(p.key || "").toLowerCase()}`
            });
            fill.style.width = `${pct}%`;
            bars.append(el("div", {
                class: "tok-row"
            }, el("div", {
                class: "tok-row-top"
            }, el("span", {
                class: "tok-row-name"
            }, p.name), el("span", {
                class: "tok-row-num"
            }, `${fmtTok(p.tokens)}${p.sharePct != null ? ` (${p.sharePct}%)` : ""}`)), el("div", {
                class: "tok-track"
            }, fill)));
        }
        box.append(bars);
    }
}

function renderHealth(health, at) {
    const hl = $("health");
    hl.replaceChildren();
    const label = {
        ok: "正常",
        quota_exhausted: "额度用完",
        login_expired: "要重登",
        offline: "离线",
        call_failed: "调用失败",
        timeout: "超时",
        cli_missing: "缺失",
        unknown: "未知"
    };
    for (const ch of health.channels || []) {
        const cls = ch.status === "ok" ? "ok" : ch.status === "login_expired" || ch.status === "cli_missing" ? "act" : "warn";
        let s = label[ch.status] || ch.status;
        if (ch.status === "quota_exhausted" && ch.retryAfter) s += ` · ${clock(ch.retryAfter)}`;
        hl.append(el("li", {}, el("span", {
            class: `dot ${cls}`
        }), ch.name, el("span", {
            class: "s"
        }, s)));
    }
    $("updated").textContent = at ? `更新于 ${clock(at)}` : "";
}

function activePaneKey() {
    return state.activeTarget === "butler" && state.legacyThreadId ? `legacy:${state.legacyThreadId}` : state.activeTarget;
}

function getActivePaneEl() {
    return $("messages").querySelector(`.msg-pane[data-pane="${CSS.escape(activePaneKey())}"]`);
}

function ensurePaneEl(paneKey) {
    const box = $("messages");
    let pane = box.querySelector(`.msg-pane[data-pane="${CSS.escape(paneKey)}"]`);
    if (!pane) {
        pane = el("div", {
            class: "msg-pane",
            "data-pane": paneKey,
            hidden: true
        });
        box.append(pane);
    }
    return pane;
}

function saveCurrentPaneScroll(paneKey) {
    if (!paneKey) return;
    const box = $("messages");
    const pane = box.querySelector(`.msg-pane[data-pane="${CSS.escape(paneKey)}"]`);
    if (!pane || pane.hidden) return;
    state.scrollMap[paneKey] = {
        top: box.scrollTop,
        nearBottom: isNearBottom()
    };
}

function restorePaneScroll(paneKey, forceBottom = false) {
    const box = $("messages");
    const saved = state.scrollMap[paneKey];
    if (forceBottom || !saved || saved.nearBottom) {
        box.scrollTop = box.scrollHeight;
        $("jump-bottom").hidden = true;
    } else {
        box.scrollTop = saved.top;
        $("jump-bottom").hidden = isNearBottom();
    }
}

const compactChatMedia = window.matchMedia("(min-width: 1180px)");

function placeTargetBar() {
    const bar = $("target-bar");
    const parent = compactChatMedia.matches ? document.querySelector(".desk-breadcrumb") : $("desk-intro");
    if (bar.parentElement !== parent) {
        if (compactChatMedia.matches) parent.append(bar); else parent.prepend(bar);
    }
}

function selectTab(key) {
    switchTarget(key);
    if (!compactChatMedia.matches) setLayout("workspace");
}

function saveTargetOrder(keys) {
    state.targetOrder = sessionTabs.normalizeOrder(keys);
    try {
        demoStorage.setItem(TARGET_ORDER_KEY, JSON.stringify(state.targetOrder));
    } catch {
        toast("顺序仅本次有效");
    }
    renderTargetBar();
    renderWorkspaceRail();
    if ($("target-order-dialog").open) renderTargetOrderList();
}

function renderTargetOrderList() {
    const tabs = sessionTabs.tabTargets(state.view?.targets, state.targetOrder);
    const keys = tabs.map(t => t.key);
    const list = $("target-order-list");
    const focus = document.activeElement?.dataset?.orderFocus;
    list.replaceChildren(...tabs.map((t, index) => {
        const move = (destination, direction) => el("button", {
            type: "button",
            disabled: destination === index,
            "aria-label": sessionTabs.label(t) + direction,
            "data-order-focus": t.key + direction,
            onclick: () => saveTargetOrder(sessionTabs.moveTarget(keys, t.key, destination))
        }, direction === "置顶" ? "置顶" : direction === "前移" ? "↑" : "↓");
        return el("li", {}, el("span", {
            class: "target-order-name"
        }, sessionTabs.label(t)), t.key === sessionTabs.HOME ? el("span", {
            class: "target-order-default"
        }, "固定置顶") : [ move(1, "置顶"), move(Math.max(1, index - 1), "前移"), move(Math.min(keys.length - 1, index + 1), "后移") ]);
    }));
    if (focus) {
        const buttons = [ ...list.querySelectorAll("[data-order-focus]") ];
        const previous = buttons.find(b => b.dataset.orderFocus === focus);
        const next = previous && (previous.disabled ? [ ...previous.parentElement.querySelectorAll("button") ].find(b => !b.disabled) : previous);
        (next || $("target-order-dialog").querySelector(".target-order-done"))?.focus();
    }
}

function renderTargetBar() {
    const bar = $("target-bar");
    if (state.targetDragKey) return;
    const targets = state.view?.targets || [];
    const tabs = sessionTabs.tabTargets(targets, state.targetOrder);
    const otherExtra = targets.filter(t => t.primary === false);
    const sig = JSON.stringify([ state.activeTarget, state.legacyThreadId, tabs.map(t => [ t.key, sessionTabs.label(t), t.status, Boolean(state.liveStreams[t.key]?.active || t.typing), isUnread(`target:${t.key}`, t.lastId, t.lastFrom), t.desc ]), otherExtra.map(t => [ t.key, t.short ]) ]);
    if (state.secSigs.targetBar === sig) return;
    state.secSigs.targetBar = sig;
    const prevScroll = bar.querySelector(".target-tab-list")?.scrollLeft || 0;
    const focusedKey = bar.contains(document.activeElement) ? document.activeElement.dataset.targetKey : null;
    const sortFocused = document.activeElement?.classList.contains("target-sort");
    const list = el("div", {
        class: "target-tab-list"
    });
    for (const t of tabs) {
        const unread = isUnread(`target:${t.key}`, t.lastId, t.lastFrom);
        const live = Boolean(state.liveStreams[t.key]?.active || t.typing);
        const active = state.activeTarget === t.key && !state.legacyThreadId;
        const button = el("button", {
            class: `target-pill ${active ? "active" : ""}`,
            "data-target-key": t.key,
            "aria-pressed": String(active),
            type: "button",
            draggable: "true",
            title: t.desc || sessionTabs.label(t),
            onclick: () => selectTab(t.key),
            ondragstart: e => {
                state.targetDragKey = t.key;
                e.dataTransfer.effectAllowed = "move";
                e.dataTransfer.setData("text/plain", t.key);
                button.classList.add("dragging");
            },
            ondragover: e => {
                if (!state.targetDragKey || state.targetDragKey === t.key) return;
                e.preventDefault();
                e.dataTransfer.dropEffect = "move";
                button.classList.add("drop-target");
            },
            ondragleave: () => button.classList.remove("drop-target"),
            ondrop: e => {
                e.preventDefault();
                const source = state.targetDragKey;
                state.targetDragKey = "";
                button.classList.remove("drop-target");
                const keys = sessionTabs.tabTargets(state.view?.targets, state.targetOrder).map(x => x.key);
                const destination = keys.indexOf(t.key);
                if (source && source !== t.key && keys.includes(source) && destination >= 0) saveTargetOrder(sessionTabs.moveTarget(keys, source, destination)); else renderTargetBar();
            },
            ondragend: () => {
                state.targetDragKey = "";
                bar.querySelectorAll(".dragging,.drop-target").forEach(b => b.classList.remove("dragging", "drop-target"));
                renderTargetBar();
            }
        }, el("span", {
            class: `dot ${live ? "online" : t.status || "offline"}`
        }), sessionTabs.label(t), unread ? el("span", {
            class: "unread-dot",
            "aria-label": "有未读"
        }) : null);
        list.append(button);
    }
    if (otherExtra.length) {
        const isExtraActive = otherExtra.some(t => t.key === state.activeTarget);
        list.append(el("select", {
            class: `target-more ${isExtraActive ? "active" : ""}`,
            "aria-label": "更多本机同步记录",
            onchange: e => {
                if (e.target.value) selectTab(e.target.value);
            }
        }, el("option", {
            value: ""
        }, "更多"), ...otherExtra.map(t => el("option", {
            value: t.key,
            selected: state.activeTarget === t.key
        }, `${sessionTabs.label(t)}（只读同步）`))));
    }
    const sort = el("button", {
        class: "target-sort",
        type: "button",
        title: "调整会话顺序",
        "aria-label": "调整会话顺序",
        onclick: () => {
            renderTargetOrderList();
            $("target-order-dialog").showModal();
        }
    }, "↕");
    bar.replaceChildren(list, ...tabs.length > 1 ? [ sort ] : []);
    list.scrollLeft = prevScroll;
    if (focusedKey) [ ...list.querySelectorAll("[data-target-key]") ].find(b => b.dataset.targetKey === focusedKey)?.focus({
        preventScroll: true
    }); else if (sortFocused && sort.isConnected) sort.focus({
        preventScroll: true
    });
}

const quoteDrafts = new Map;

function switchTarget(key) {
    if (!key) return;
    state.initialTargetPending = false;
    const prevPane = activePaneKey();
    saveCurrentPaneScroll(prevPane);
    saveComposerDraft(prevPane);
    state.activeTarget = key;
    state.legacyThreadId = null;
    if (activePaneKey() !== prevPane) state.forcedDeliveryMode = "";
    restoreComposerDraft();
    state.showLegacyTopics = false;
    state.briefCard = null;
    if (state.search.open) closeChatSearch();
    state.channelData = state.channels[key] || synthesizeFallbackChannel(key);
    markActiveTargetRead();
    updateTargetSelectionUI();
    renderChatHeader();
    renderMessages(false, true);
}

function isNearBottom() {
    const box = $("messages");
    return box.scrollHeight - box.scrollTop - box.clientHeight < 110;
}

function scrollMessagesBottom() {
    const box = $("messages");
    box.scrollTop = box.scrollHeight;
    $("jump-bottom").hidden = true;
}

function renderPaneDom(paneKey, d) {
    const pane = ensurePaneEl(paneKey);
    const targetKey = paneKey.startsWith("legacy:") ? "butler" : paneKey;
    const isLegacy = paneKey.startsWith("legacy:");
    const ls = !isLegacy && state.liveStreams[targetKey] || d?.liveStream || null;
    const msgs = dedupeClientMessages(d?.messages || [], ls);
    const lastMsg = msgs[msgs.length - 1];
    const isActive = paneKey === activePaneKey();
    const briefSig = isActive && state.briefCard ? state.briefCard.at : "";
    const chRuns = (state.arena.runs || []).filter(r => r.targetKey === targetKey);
    const raceSig = chRuns.map(r => `${r.id}:${r.updatedAt || ""}:${state.arena.tabByRun[r.id] || ""}`).join(",");
    const sig = `${paneKey}:${d?.id || ""}:${msgs.length}:${lastMsg?.id || ""}:${lastMsg?.text?.length || 0}:${lastMsg?.at || ""}:${Boolean(d?.readonly)}:${briefSig}:${raceSig}`;
    if (state.paneSigs[paneKey] === sig) {
        return false;
    }
    state.paneSigs[paneKey] = sig;
    pane.replaceChildren();
    for (let i = 0; i < msgs.length; i++) {
        const m = msgs[i];
        if (m.from === "system") {
            const badge = m.kind === "delivery" ? "送达状态" : "协同事件";
            const flat = String(m.text || "").replace(/\s+/g, " ").trim();
            const short = flat.length > 96 ? flat.slice(0, 96) + "…" : flat;
            if (flat.length > 96) {
                const sBody = el("div", {
                    class: "sys-body md-body",
                    html: md(m.text)
                });
                pane.append(el("details", {
                    class: "msg system",
                    "data-idx": String(i)
                }, el("summary", {}, el("span", {
                    class: "sys-badge"
                }, badge), short, el("span", {
                    class: "sys-time"
                }, clock(m.at))), sBody));
            } else {
                pane.append(el("div", {
                    class: "msg system",
                    "data-idx": String(i)
                }, el("span", {
                    class: "sys-badge"
                }, badge), short, el("span", {
                    class: "sys-time"
                }, clock(m.at))));
            }
            continue;
        }
        const parsed = {
            text: m.text
        }, fileNodes = [], deliverableStrip = null, actionNodes = [], traceNode = null;
        const bodyEl = el("div", {
            class: "md-body"
        });
        if (m.from === "me") bodyEl.textContent = m.text; else bodyEl.innerHTML = md(m.text);
        const whoNode = m.who ? el("div", {
            class: "who"
        }, sessionTabs.speaker(d, m)) : null;
        const isLongDoc = m.from === "agent" && (String(parsed.text || "").length >= 650 || /\n##\s+/.test(parsed.text || "") || /\n\|.+\|\n\|[-:| ]+\|/.test(parsed.text || ""));
        const acts = el("div", {
            class: "msg-acts"
        }, el("button", {
            class: "msg-act-btn",
            type: "button",
            onclick: () => copyText(m.text || "", "已复制原文")
        }, "复制"), !d?.readonly ? el("button", {
            class: "msg-act-btn",
            type: "button",
            onclick: () => askInChat(String(parsed.text || m.text || "").replace(/\s+/g, " ").slice(0, 42), String(parsed.text || m.text || "").slice(0, 600))
        }, "引用") : null, isLongDoc ? el("button", {
            class: "msg-act-btn is-doc",
            type: "button",
            onclick: () => openArtifact(parsed.text || m.text || "", `${sessionTabs.speaker(d, m)} · ${clock(m.at)}`, !d?.readonly)
        }, "阅读") : null);
        const raceNodes = null;
        const foot = el("div", {
            class: "msg-foot"
        }, acts, el("div", {
            class: "when"
        }, clock(m.at)));
        pane.append(el("div", {
            class: `msg ${m.from}${m.source === "optimistic" ? " is-optimistic" : ""}`,
            "data-idx": String(i),
            "data-msg-id": m.id || "",
            "data-source": m.source || "",
            "data-at": m.at || "",
            "data-raw": (m.text || "").slice(0, 3e3)
        }, whoNode, traceNode, bodyEl, deliverableStrip, actionNodes, fileNodes, raceNodes, foot));
    }
    return true;
}

function renderMessages(forceScroll = false, switched = false) {
    const box = $("messages");
    const paneKey = activePaneKey();
    const d = state.channelData;
    const wasNearBottom = forceScroll || !switched && isNearBottom();
    renderPaneDom(paneKey, d);
    for (const child of box.children) {
        if (child.classList?.contains("msg-pane")) {
            child.hidden = child.dataset.pane !== paneKey;
        }
    }
    if (switched) {
        restorePaneScroll(paneKey, forceScroll);
    } else if (wasNearBottom) {
        scrollMessagesBottom();
    }
    if (state.search.open && state.search.q) applyChatSearch();
}

function openChatSearch() {
    state.search.open = true;
    $("chat-search-bar").hidden = false;
    $("chat-search-input").focus();
    $("chat-search-input").select();
}

function closeChatSearch() {
    state.search.open = false;
    state.search.q = "";
    state.search.hits = [];
    state.search.idx = -1;
    $("chat-search-bar").hidden = true;
    $("chat-search-input").value = "";
    $("chat-search-count").textContent = "";
    $("messages").querySelectorAll(".search-hit, .search-cur").forEach(n => n.classList.remove("search-hit", "search-cur"));
}

function applyChatSearch() {
    const q = $("chat-search-input").value.trim().toLowerCase();
    state.search.q = q;
    const activePane = getActivePaneEl();
    const nodes = activePane ? [ ...activePane.querySelectorAll(".msg") ] : [];
    nodes.forEach(n => n.classList.remove("search-hit", "search-cur"));
    if (!q) {
        state.search.hits = [];
        state.search.idx = -1;
        $("chat-search-count").textContent = "";
        return;
    }
    const hits = nodes.filter(n => (n.textContent || "").toLowerCase().includes(q));
    hits.forEach(n => n.classList.add("search-hit"));
    state.search.hits = hits;
    state.search.idx = hits.length ? hits.length - 1 : -1;
    focusSearchHit();
}

function focusSearchHit() {
    const {hits: hits, idx: idx} = state.search;
    $("messages").querySelectorAll(".search-cur").forEach(n => n.classList.remove("search-cur"));
    if (!hits.length || idx < 0) {
        $("chat-search-count").textContent = state.search.q ? "0 条" : "";
        return;
    }
    const cur = hits[idx];
    cur.classList.add("search-cur");
    cur.scrollIntoView({
        behavior: "smooth",
        block: "center"
    });
    $("chat-search-count").textContent = `${idx + 1} / ${hits.length}`;
}

function saveComposerDraft(pane) {
    if (state.quote) quoteDrafts.set(pane, state.quote); else quoteDrafts.delete(pane);
    const value = $("chat-text").value;
    if (value) state.composerDrafts.set(pane, value); else state.composerDrafts.delete(pane);
}

function restoreComposerDraft() {
    state.quote = quoteDrafts.get(activePaneKey()) || null;
    $("quote-chip").hidden = !state.quote;
    $("quote-txt").textContent = state.quote ? "引用：" + state.quote.title : "";
    const ta = $("chat-text");
    ta.value = state.composerDrafts.get(activePaneKey()) || "";
    autoGrow(ta);
}

function autoGrow(t) {
    t.style.height = "auto";
    t.style.height = Math.min(t.scrollHeight, 180) + "px";
}

function bind() {
    setLayout("workspace");
    setSendOnEnter(!IS_TOUCH);
    placeTargetBar();
    compactChatMedia.addEventListener("change", placeTargetBar);
    $("target-order-dialog").addEventListener("close", () => $("target-bar").querySelector(".target-sort")?.focus());
    document.addEventListener("click", e => {
        for (const menu of document.querySelectorAll(".compact-menu[open], .msg-more[open]")) {
            if (!menu.contains(e.target) || e.target.closest("button")) menu.open = false;
        }
    });
    $("desk-nav-toggle").onclick = () => setDeskNavigation(!document.body.classList.contains("desk-nav-open"));
    $("panel-channel-toggle").onclick = () => setDeskNavigation(true);
    $("desk-nav-scrim").onclick = $("desk-nav-dismiss").onclick = () => setDeskNavigation(false, true);
    deskNavigationMedia.addEventListener("change", () => setDeskNavigation(false));
    document.addEventListener("keydown", event => {
        if (!document.body.classList.contains("desk-nav-open")) return;
        if (event.key === "Escape") {
            event.preventDefault();
            setDeskNavigation(false, true);
            return;
        }
        if (event.key !== "Tab") return;
        const reachable = Array.from($("workspace-rail").querySelectorAll("button, summary, a[href]")).filter(node => node.getClientRects().length && !node.disabled);
        const first = reachable[0], last = reachable.at(-1);
        if (event.shiftKey && document.activeElement === first) {
            event.preventDefault();
            last?.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first?.focus();
        }
    });
    document.querySelectorAll("[data-layout-btn]").forEach(b => {
        b.onclick = () => setLayout(b.dataset.layoutBtn);
    });
    $("rail-open-cockpit").onclick = () => setLayout("cockpit");
    $("rail-timeline-toggle").onclick = () => {
        state.timelineExpanded = !state.timelineExpanded;
        state.secSigs.rail = "";
        renderWorkspaceRail();
    };
    if ($("btn-vault")) $("btn-vault").onclick = () => {
        $("main-more").open = false;
        outcomesView.tab = "overview";
        outcomesView.project = "";
        outcomesView.kind = "全部";
        outcomesView.query = "";
        setLayout("outcomes");
    };
    const ta = $("chat-text");
    ta.spellcheck = false;
    ta.autocomplete = "off";
    ta.addEventListener("input", () => autoGrow(ta));
    ta.addEventListener("keydown", ev => {
        if (ev.key === "Enter" && !ev.isComposing && !ev.shiftKey && (state.sendOnEnter || ev.metaKey || ev.ctrlKey)) {
            ev.preventDefault();
            $("chat-form").requestSubmit();
        }
    });
    for (const kind of [ "dragover", "drop", "paste" ]) document.addEventListener(kind, e => {
        if (kind !== "paste" || e.clipboardData?.files?.length) e.preventDefault();
    }, true);
    $("chat-form").onsubmit = async ev => {
        ev.preventDefault();
        const question = ta.value.trim();
        if (!question) return;
        const text = state.quote ? "> " + state.quote.text + "\n\n" + question : question;
        const key = state.activeTarget;
        try {
            await api("/api/targets/" + key + "/messages", {
                body: {
                    text: text
                }
            });
            clearQuote();
            ta.value = "";
            autoGrow(ta);
            renderMessages(true);
        } catch (error) {
            toast(error.message);
        }
    };
    $("quote-clear").onclick = clearQuote;
    $("jump-bottom").onclick = scrollMessagesBottom;
    $("send-mode-toggle").onclick = () => setSendOnEnter(!state.sendOnEnter);
    $("artifact-close").onclick = closeArtifact;
    $("artifact-copy").onclick = () => copyText(state.artifact?.raw || "");
    $("chat-search-close").onclick = closeChatSearch;
    $("chat-search-prev").onclick = () => stepSearch(-1);
    $("chat-search-next").onclick = () => stepSearch(1);
    $("chat-search-input").oninput = applyChatSearch;
    $("chat-search-input").onkeydown = e => {
        if (e.key === "Enter") stepSearch(e.shiftKey ? -1 : 1);
    };
    $("privacy-toggle").onclick = () => setPrivacy(!state.privacy);
    $("btn-token-hub").onclick = $("rail-tok-n").onclick = openTokenHub;
    $("rail-digest-btn").onclick = async () => openArtifact((await api("/api/shared-digest")).data.digest.markdown, tr("共享摘要", "Shared digest"), false);
    $("wr-open-vault-btn").onclick = () => $("btn-vault").click();
    $("wr-refresh-btn").onclick = () => loadAndRenderWarRoom(true);
    document.addEventListener("keydown", e => {
        if (e.key === "Escape") {
            if (state.artifact) closeArtifact(); else if (state.search.open) closeChatSearch(); else if ($("main-more").open) $("main-more").open = false;
        } else if (e.altKey && /^[1-4]$/.test(e.key)) {
            const chosen = sessionTabs.tabTargets(state.view?.targets, state.targetOrder)[+e.key - 1];
            if (chosen) {
                e.preventDefault();
                setLayout("workspace");
                switchTarget(chosen.key);
            }
        }
    });
}

function fmtBytes(n) {
    const v = Number(n || 0);
    if (!isFinite(v) || v <= 0) return "0 B";
    if (v >= 1024 ** 3) return (v / 1024 ** 3).toFixed(2) + " GB";
    if (v >= 1024 ** 2) return (v / 1024 ** 2).toFixed(1) + " MB";
    if (v >= 1024) return Math.round(v / 1024) + " KB";
    return v + " B";
}

async function loadAndRenderWarRoom(force = false, background = false) {
    const grid = $("wr-grid");
    if (!grid) return;
    if (!force && state.warroom.data && Date.now() - state.warroom.fetchedAt < 2e4) {
        renderWarRoom();
        return;
    }
    if (!state.warroom.data) {
        grid.replaceChildren(el("p", {
            class: "empty"
        }, "正在加载项目…"));
    }
    if (background && (state.warroom.loading || state.layout !== "warroom")) return;
    const ticket = (state.warroom.ticket || 0) + 1;
    state.warroom.ticket = ticket;
    state.warroom.loading = true;
    try {
        const r = await api("/api/warroom");
        if (ticket !== state.warroom.ticket || background && state.layout !== "warroom") return;
        if (r?.data) {
            const incoming = r.data.warroom?.system?.updated_at;
            const prior = state.warroom.data?.warroom?.system?.updated_at;
            if (prior && (!Number.isFinite(Date.parse(incoming)) || Date.parse(incoming) < Date.parse(prior))) return;
            if (background && incoming && incoming === prior) return;
            state.warroom.data = r.data;
            state.warroom.fetchedAt = Date.now();
            const projs = Array.isArray(r.data.projects) ? r.data.projects : [];
            if (state.warroom.activeProject == null) {
                state.warroom.activeProject = ButlerProjectRoadmap.initialProject(r.data.warroom?.system?.roadmap, projs);
            }
            if (![ "portfolio", "system" ].includes(state.warroom.activeProject) && !projs.some(p => p.id === state.warroom.activeProject)) {
                state.warroom.activeProject = "portfolio";
            }
            renderWarRoom();
        }
    } catch (e) {
        if (ticket !== state.warroom.ticket || background && state.warroom.data) return;
        if (!state.warroom.data) grid.replaceChildren(el("p", {
            class: "empty"
        }, e.message), el("button", {
            class: "mini-btn",
            type: "button",
            onclick: () => loadAndRenderWarRoom(true)
        }, "重新加载"));
        toast(e.message);
    } finally {
        if (ticket === state.warroom.ticket) state.warroom.loading = false;
    }
}

const projectDisclosure = new Map;

function replaceProjectContent(grid, pid, ...content) {
    const active = document.activeElement;
    const key = grid.dataset.project === pid && grid.contains(active) && active?.dataset.prFocus;
    const scroller = $("main");
    const top = key && active.getBoundingClientRect().top;
    grid.dataset.project = pid;
    grid.replaceChildren(...content);
    if (!key) return;
    const target = Array.from(grid.querySelectorAll("[data-pr-focus]")).find(node => node.dataset.prFocus === key);
    if (!target || !target.getClientRects().length) return;
    target.focus({
        preventScroll: true
    });
    if (scroller && scroller.scrollHeight > scroller.clientHeight) {
        scroller.scrollTop += target.getBoundingClientRect().top - top;
    }
}

function renderWarRoom() {
    const d = state.warroom.data;
    const tabsBox = $("wr-proj-tabs");
    const grid = $("wr-grid");
    if (!d || !tabsBox || !grid) return;
    const projects = Array.isArray(d.projects) ? d.projects : [ ...getProjectMetaMap().values() ].filter(p => p.id !== "other" && !p.archived);
    const pid = state.warroom.activeProject || "portfolio";
    const en = document.documentElement.dataset.uiLang === "en";
    const choose = id => {
        state.warroom.activeProject = id;
        renderWarRoom();
        $("main").scrollTop = 0;
    };
    const follow = (id, title) => askInChat(title || id, en ? `About ${id} · ${title || ""}: ` : `关于工单 ${id}「${title || ""}」：`);
    const curProj = projects.find(p => p.id === pid);
    const portfolioName = en ? "Project portfolio" : "项目总览";
    const systemName = en ? "System" : "系统";
    const selector = el("select", {
        class: "pr-project-select",
        "aria-label": en ? "Switch project" : "切换项目",
        onchange: e => choose(e.target.value)
    }, el("option", {
        value: "portfolio"
    }, portfolioName), ...projects.map(p => el("option", {
        value: p.id
    }, p.name)));
    selector.value = pid;
    const title = el("h2", {
        class: "pr-page-title"
    }, curProj?.name || (pid === "system" ? systemName : portfolioName));
    tabsBox.setAttribute("role", "group");
    tabsBox.setAttribute("aria-label", en ? "Project navigation" : "项目导航");
    const chooser = el("label", {
        class: "pr-chooser"
    }, el("span", {
        "aria-hidden": "true"
    }, en ? "Switch project" : "切换项目"), selector);
    const focusWasOnChooser = tabsBox.contains(document.activeElement);
    tabsBox.replaceChildren(title, chooser);
    if (focusWasOnChooser) selector.focus({
        preventScroll: true
    });
    const wr = d.warroom || {};
    const roadmap = ButlerProjectRoadmap.render(d, curProj, projects, {
        el: el,
        openProject: choose,
        follow: follow,
        connected: currentWorkConnected
    });
    if (!curProj) {
        replaceProjectContent(grid, pid, roadmap);
        return;
    }
    const docObj = wr.projectDocs?.[pid] || null;
    const ledgerObj = wr.projectLedger?.[pid] || {
        decisions: [],
        events: []
    };
    const ghObj = wr.githubRadar?.[pid] || null;
    const links = ButlerProjectRoadmap.model(d, curProj);
    const docCard = el("section", {
        class: "block wr-card"
    }, el("div", {
        class: "wr-card-head"
    }, el("h3", {}, `${curProj.name} · 项目资料`), el("span", {
        class: "head-meta"
    }, docObj?.updatedAt ? `刷新于 ${ago(docObj.updatedAt)}` : "待生成")), docObj?.markdown ? el("div", {
        class: "wr-doc-body md-body priv-mask",
        html: md(docObj.markdown)
    }) : el("p", {
        class: "empty"
    }, `暂无「${curProj.name}」的项目文档。`));
    const ledList = el("div", {
        class: "wr-ledger-list priv-mask"
    });
    for (const dec of (ledgerObj.decisions || []).slice(0, 6)) {
        ledList.append(el("div", {
            class: "wr-item"
        }, el("div", {
            class: "wr-item-top"
        }, el("span", {}, `📌 [${dec.id}] ${dec.rule}`), el("span", {
            class: "head-meta"
        }, dec.ts || "")), dec.quote ? el("div", {
            class: "tok-card-sub"
        }, `原话：「${dec.quote}」`) : null));
    }
    for (const ev of (ledgerObj.events || []).slice(0, 5)) {
        ledList.append(el("div", {
            class: "wr-item"
        }, el("div", {
            class: "wr-item-top"
        }, el("span", {}, `✅ [${ev.id}] ${ev.summary}`), el("span", {
            class: "head-meta"
        }, `${ev.slug || ""} · ${ev.ts || ""}`))));
    }
    if (!ledList.children.length) ledList.append(el("p", {
        class: "empty"
    }, "该项目暂无账本拍板或近期核实事件。"));
    const ledgerCard = el("section", {
        class: "block wr-card"
    }, el("div", {
        class: "wr-card-head"
    }, el("h3", {}, "项目决定与交付记录"), el("button", {
        class: "mini-btn",
        type: "button",
        onclick: () => openTokenHub("project")
    }, "看项目算力投入")), ledList);
    const rightCards = [];
    const ctrlRow = el("div", {
        class: "ops-btns"
    }, ...state.view.targets.map(row => el("button", {
        class: "mini-btn",
        type: "button",
        onclick: () => {
            setLayout("workspace");
            switchTarget(row.key);
        }
    }, row.name)));
    const taskBox = el("div", {
        class: "wr-pr-list"
    });
    const task = ({row: t, kind: kind}) => {
        const status = kind === "done" ? en ? "Complete" : "已完成" : t.status === "blocked" ? tr("待决定", "Decision needed") : t.status === "in_review" ? en ? "In review" : "待验收" : t.queued ? en ? "Queued" : "已排队" : en ? "In progress" : "进行中";
        const pct = t.progress?.pct;
        const progress = Number.isFinite(pct) ? `${status} · ${t.progress.exact === false ? en ? "~" : "约 " : ""}${pct}%` : status;
        return el("div", {
            class: "wr-item"
        }, el("div", {
            class: "wr-item-top"
        }, el("span", {
            class: "priv-mask"
        }, [ t.identifier, t.title ].filter(Boolean).join(" · ")), el("span", {
            class: "tok-roi-pill info"
        }, progress)), el("div", {
            class: "tok-card-sub priv-mask"
        }, [ whoText(t.who), t.progress?.label ].filter(Boolean).join(" · ")), el("button", {
            class: "mini-btn",
            type: "button",
            onclick: () => follow(t.identifier || t.issueId || t.id, t.title)
        }, "追问"));
    };
    if (links.work.length) taskBox.append(...links.work.map(task)); else taskBox.append(el("p", {
        class: "empty"
    }, "暂无已关联的工单。"));
    if (links.hints.length) taskBox.append(el("details", {
        class: "pr-hints"
    }, el("summary", {}, `标题匹配 · ${links.hints.length}`), ...links.hints.map(task)));
    rightCards.push(el("section", {
        class: "block wr-card"
    }, el("div", {
        class: "wr-card-head"
    }, el("h3", {}, "关联工单与负责人")), ctrlRow, taskBox));
    const openProjectFiles = () => {
        outcomesView.tab = "overview";
        outcomesView.project = pid;
        outcomesView.kind = "全部";
        outcomesView.query = "";
        outcomesView.limit = 20;
        setLayout("outcomes");
    };
    rightCards.push(el("section", {
        class: "block wr-card"
    }, el("p", {
        class: "empty"
    }, en ? "Designs, reports and data for this project." : "查看本项目的设计稿、报告和数据。"), el("button", {
        class: "mini-btn",
        type: "button",
        onclick: openProjectFiles
    }, en ? "Open project files" : "查看项目文件")));
    const disclosure = (id, zh, english, count, card) => {
        if (!card) return null;
        const key = `${pid}:${id}`;
        const detail = el("details", {
            class: "pr-project-disclosure wb-disclosure",
            open: projectDisclosure.get(key) || false
        }, el("summary", {}, el("span", {}, en ? english : zh), count == null ? null : el("small", {}, String(count))), card);
        detail.addEventListener("toggle", () => {
            if (detail.isConnected) projectDisclosure.set(key, detail.open);
        });
        return detail;
    };
    const engineering = ghObj ? rightCards[0] : null;
    const linked = rightCards[ghObj ? 1 : 0];
    const files = rightCards[ghObj ? 2 : 1];
    const records = el("section", {
        class: "pr-project-records wb-surface",
        "aria-label": en ? "Project records" : "项目明细"
    }, el("h3", {}, en ? "Project records" : "项目明细"), disclosure("tasks", "关联工单", "Related issues", links.work.length, linked), disclosure("documents", "项目资料", "Project documents", null, docCard), disclosure("ledger", "历史与决定", "History & decisions", (ledgerObj.decisions || []).length + (ledgerObj.events || []).length, ledgerCard), disclosure("engineering", "开发记录", "Development records", null, engineering), disclosure("files", "归档文件", "Archived files", null, files));
    replaceProjectContent(grid, pid, roadmap, records);
}

const UI_TEXT_MAP = [ [ ".layout-switch [data-layout-btn='workspace'] span", "对话", "Chat" ], [ ".layout-switch [data-layout-btn='warroom'] span", "项目", "Projects" ], [ "[data-layout-btn='outcomes'] span", "成果", "Outcomes" ], [ ".layout-switch [data-layout-btn='cockpit'] span, .desk-cockpit-nav [data-layout-btn='cockpit'] span", "总览", "Overview" ], [ ".desk-cockpit-nav [data-layout-btn='workspace'] span", "对话", "Chat" ], [ ".desk-cockpit-nav [data-layout-btn='warroom'] span", "项目", "Projects" ], [ ".desk-purpose", "项目推进 · 多设备、智能体协作", "Project delivery · agents across devices" ], [ ".desk-path-root, .desk-nav-label", "工作区", "Workspace" ], [ "#btn-cmdk span", "搜索与指令", "Search & commands" ], [ "#current-work-toggle > span", "当前工作", "Current work" ], [ "#main-more .more-label", "更多", "More" ], [ "#warroom-stage .more-label", "更多", "More" ], [ "#btn-vault", "文件与成果", "Files & outcomes" ], [ "#btn-token-hub", "用量统计", "Usage" ], [ "#rail-digest-btn", "共享摘要", "Shared Digest" ], [ "#btn-arena", "多模型对比", "Compare Models" ], [ "#privacy-toggle", "防窥模式", "Privacy Blur" ], [ "#wr-open-vault-btn", "项目文件", "Project Files" ], [ "#wr-refresh-btn", "刷新", "Refresh" ], [ "#workspace-rail .rail-head h2", "主控会话", "Sessions" ], [ "#rail-summary > summary", "工作区详情", "Workspace details" ], [ "#rail-timeline-title", "会话动态", "Recent Activity" ], [ "#rail-timeline-toggle", "查看更多", "Show more" ], [ "#rail-open-cockpit", "总览", "Overview" ], [ "#quota-block .block-head h2", "订阅额度", "Subscription Quotas" ], [ "#token-block .block-head h2", "用量", "Token Usage" ], [ "#health-block .block-head h2", "服务状态", "Services" ], [ "#advanced-settings > summary", "高级设置", "Advanced" ], [ "#tabbar [data-layout-btn='cockpit'] span", "总览", "Overview" ], [ "#tabbar [data-layout-btn='workspace'] span", "对话", "Chat" ], [ "#tabbar [data-layout-btn='warroom'] span", "项目", "Projects" ], [ "#desk-resources > summary", "设备与服务", "Devices and services" ], [ "#desk-intro h1", "工作总览", "Work overview" ], [ "#desk-intro .desk-chat-link", "进入对话", "Open chat" ] ];

const UI_HEADING_PREFIX_MAP = [ [ "#asks-block .block-head h2", "待你决定 ", "Needs your decision " ], [ "#doing-block .block-head h2", "正在做 ", "Work in progress " ], [ "#done-block .block-head h2", "工单完成记录 ", "Completed tasks " ], [ "#fleet-block .block-head h2", "设备 ", "Machines " ] ];

let _applyingUiLang = false;

function applyUiLang(lang, notify = false) {
    if (_applyingUiLang) return;
    _applyingUiLang = true;
    try {
        const target = lang === "en" ? "en" : "zh";
        document.documentElement.lang = target === "en" ? "en" : "zh-CN";
        document.documentElement.dataset.uiLang = target;
        try {
            demoStorage.setItem("butler_lang", target);
        } catch {}
        updateDeskLocation();
        for (const [id, zh, en] of [ [ "current-work-toggle", "当前工作", "Current work" ], [ "desk-nav-toggle", "会话与导航", "Sessions and navigation" ], [ "panel-channel-toggle", "切换会话", "Switch session" ], [ "desk-nav-scrim", "关闭导航", "Close navigation" ], [ "desk-nav-dismiss", "关闭导航", "Close navigation" ], [ "btn-cmdk", "搜索与指令", "Search & commands" ] ]) $(id)?.setAttribute("aria-label", target === "en" ? en : zh);
        const chromeLabels = [ [ ".layout-switch, #tabbar", "工作区", "Workspace" ], [ "#workspace-rail", "主控会话侧栏", "Workspace navigation" ], [ "#main-more > summary", "更多功能", "More tools" ], [ "#current-work-rail", "当前工作", "Current work" ], [ "#outcomes-stage", "文件与成果", "Files & outcomes" ], [ "#warroom-stage", "项目进度", "Projects" ] ];
        for (const [selector, zh, en] of chromeLabels) {
            document.querySelectorAll(selector).forEach(node => node.setAttribute("aria-label", target === "en" ? en : zh));
        }
        const btn = $("lang-toggle");
        if (btn) btn.textContent = target === "en" ? "中文" : "EN";
        document.title = target === "en" ? "Butler OS · Workspace" : "Butler OS · 工作台";
        for (const [sel, zhTxt, enTxt] of UI_TEXT_MAP) {
            document.querySelectorAll(sel).forEach(node => {
                node.textContent = target === "en" ? enTxt : zhTxt;
            });
        }
        for (const [sel, zhPre, enPre] of UI_HEADING_PREFIX_MAP) {
            const node = document.querySelector(sel);
            if (node && node.firstChild && node.firstChild.nodeType === Node.TEXT_NODE) {
                node.firstChild.nodeValue = target === "en" ? enPre : zhPre;
            }
        }
        const rows = document.querySelectorAll("#rail-summary .rail-mini-lbl");
        if (rows[0]) rows[0].textContent = target === "en" ? "Pending" : "待拍板";
        if (rows[1]) rows[1].textContent = target === "en" ? "Machines" : "在线设备";
        renderDesk(state.view, target);
        if (state.layout === "outcomes") void renderOutcomesPage();
        if (state.layout === "warroom" && state.warroom.data) renderWarRoom();
        if (typeof window.__onButlerLangChange === "function") {
            try {
                window.__onButlerLangChange(target);
            } catch {}
        }
        if (notify) toast(target === "en" ? "Switched UI to English" : "界面已切换为中文");
    } finally {
        _applyingUiLang = false;
    }
}

function skipDemo() {
    return null;
}

function syncProjectFreshness() {}

function dedupeClientMessages(messages) {
    return messages;
}

function getProjectMetaMap() {
    return new Map((state.view?.projects || []).map(row => [ row.id, row ]));
}

const tr = (zh, en) => demoEnglish ? en : zh;

function previewVaultItem(file) {
    const item = state.vault.data.items.find(x => x.id === file.id);
    if (!item) return;
    const report = item.mime === "text/csv" ? item.content.trim().split(/\r?\n/).map((line, i) => "| " + line.split(",").join(" | ") + " |" + (i ? "" : "\n| --- | --- | --- | --- | --- |")).join("\n") : item.content;
    openArtifact(report, item.name, false);
}

function openTokenHub() {
    setLayout("cockpit", "token-block");
}

function renderChatHeader() {
    const channel = state.channelData;
    if (!channel) return;
    document.querySelector(".panel-channel-glyph use")?.setAttribute("href", "#desk-" + deskGlyphFor(channel.key));
    $("chat-sub-title").textContent = sessionTabs.label(channel);
    const isHome = channel.key === sessionTabs.HOME;
    $("chat-model-pill").hidden = false;
    $("chat-model-pill").textContent = isHome ? tr("在岗 · ", "On duty · ") + channel.model : channel.model;
    $("chat-sub-meta").textContent = isHome ? tr("随时可聊", "Available anytime") + " · " + channel.sessionTitle : channel.desc + " · " + channel.sessionTitle;
    $("chat-sub-actions").replaceChildren(el("button", {
        type: "button",
        class: "mini-btn",
        onclick: openChatSearch
    }, tr("搜索", "Search")));
    $("chat-text").placeholder = tr("向" + (isHome ? "" : " ") + sessionTabs.label(channel) + (isHome ? "" : " ") + "提问，试试演示回复…", "Try a sample question for " + sessionTabs.label(channel) + "…");
}

function stepSearch(offset) {
    const x = state.search;
    if (x.hits.length) x.idx = (x.idx + offset + x.hits.length) % x.hits.length;
    focusSearchHit();
}

const labels = {
    "成果": "Outcomes",
    "正在加载项目…": "Loading projects…",
    "调整仅在本页生效。": "Changes apply to this page only.",
    "切换对话对象": "Switch session",
    "有未读": "Unread",
    "工单摘要": "Work summary",
    "文档与方案大屏阅读": "Document reader",
    "追问": "Ask",
    "复制": "Copy",
    "引用": "Quote",
    "阅读": "Read",
    "推荐": "Suggested",
    "取消": "Cancel",
    "确定": "Confirm",
    "我有别的想法…": "Another idea…",
    "发送": "Send",
    "待推进": "Pending",
    "排队中": "Queued",
    "待验收": "In review",
    "今天": "Today",
    "昨天": "Yesterday",
    "刚刚": "Just now",
    "关闭": "Close",
    "关闭 ✕": "Close ✕",
    "查看更多": "Show more",
    "主控会话": "Sessions",
    "调节顺序": "Reorder",
    "待你决定": "Decisions",
    "待确认": "Pending",
    "调整会话顺序": "Reorder sessions",
    "Enter 发送 · Shift+Enter 换行": "Enter to send · Shift+Enter for a new line",
    "⌘↵ 发送 · Enter 换行": "Ctrl/⌘ + Enter to send",
    "正常": "OK",
    "今日消耗": "Today",
    "近 7 天": "Last 7 days",
    "演示数据": "Sample data",
    "Actions 本月": "Actions this month",
    "设备": "Devices",
    "服务状态": "Services",
    "查看用量统计": "View usage",
    "关联工单与负责人": "Issues and owners",
    "项目决定与交付记录": "Decisions and deliveries",
    "看项目算力投入": "View usage",
    "返回最新": "Jump to latest",
    "↓ 回到最新": "↓ Latest",
    "显示较少": "Show less",
    "现在没有要你拍板的事。": "No open decisions.",
    "下次打开时显示排在首位的会话。": "This order applies only to this page.",
    "补充说明（可不写）": "Optional note",
    "想补充的话（可不写）": "Optional note",
    "说说你的想法": "Describe your idea",
    "关闭文档抽屉": "Close document",
    "取消引用": "Remove quote",
    "切换发送快捷键": "Change the send shortcut",
    "更多功能": "More tools",
    "点击引用这条跨主控动态到输入框": "Quote this update",
    "搜索本对话关键词（Enter 下一条，Esc 关闭）…": "Search this conversation…",
    "按实际完成项计算": "Based on completed checks",
    "模拟执行中": "Simulated run",
    "完成": "Done",
    "0 条": "0 results",
    "工作区": "Workspace",
    "成果视图": "File views",
    "文件与成果": "Files & outcomes",
    "已复制原文": "Copied"
};

function localize() {
    if (!demoEnglish) return;
    const translate = s => labels[s] || s.replace(/刚刚/g, "Just now").replace(/^确定：/, "Confirm · ").replace(/^引用：/, "Quote · ").replace(/提出$/, "").replace(/(\d+) 分钟前/g, "$1m ago").replace(/(\d+) 小时前/g, "$1h ago").replace(/(\d+) 天前/g, "$1d ago").replace(/会话动态（(\d+) 路）/, "Activity ($1)").replace(/^查看更多 /, "Show more ").replace(/^今日 /, "Today ").replace("更新于 ", "Updated ").replace("刷新于 ", "Updated ").replace(" · 项目资料", " · Documents").replace("（快捷键 Alt+", " (Alt+").replace(/(Alt\+\d)）/, "$1)").replace("队列概览：", "Queue · ").replace("项待开始", "to start").replace("项验收中", "in review").replace("项等外部条件", "blocked").replace("项暂缓", "deferred").replace(/主线与待办 · (\d+) 项（未计入正在做）/, "Other work · $1").replace("工位已核对", "seats checked").replace("已跑 ", "Running for ").replace(/(\d+) 分钟/g, "$1 min").replace("输出 ", "Output ").replace("缓存 ", "cached ");
    const nodes = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (nodes.nextNode()) {
        const n = nodes.currentNode;
        if (!/[\u3400-\u9fff]/.test(n.data) || n.parentElement.closest(".md-body,textarea,#showcase,script")) continue;
        const value = translate(n.data.trim());
        if (value !== n.data.trim()) n.data = value;
    }
    for (const el of document.querySelectorAll("[title],[aria-label],[placeholder]")) {
        for (const attr of [ "title", "aria-label", "placeholder" ]) {
            const s = el.getAttribute(attr);
            if (s && s !== translate(s)) el.setAttribute(attr, translate(s));
        }
    }
}

async function startDemo() {
    if (!window.demoStorage) throw Error("Demo data unavailable");
    const flip = $("showcase-lang");
    flip.textContent = tr("English", "中文");
    flip.lang = tr("en", "zh-CN");
    flip.href = "index.html?lang=" + tr("en", "zh");
    $("showcase-logic").textContent = tr("完整逻辑", "The full logic");
    $("showcase-logic").href = tr("logic.html?lang=zh", "logic.html?lang=en");
    $("showcase-mode").textContent = tr("离线演示", "Offline demo");
    $("showcase-note").textContent = tr("拾光为虚构产品，仅作演示。如有雷同，纯属巧合。", "Daybook is a fictional product shown for illustration. Any resemblance to actual products is coincidental.");
    document.querySelector(".composer-foot")?.prepend(el("span", {
        class: "demo-tip"
    }, tr("预设回复 · 刷新后重置", "Preset replies · Reload to reset")));
    applyUiLang(tr("zh", "en"));
    bind();
    const footer = $("showcase");
    new ResizeObserver(() => document.documentElement.style.setProperty("--demo-footer", footer.offsetHeight + "px")).observe(footer);
    await loadView();
    await loadAllChannels();
    window.demoNavigation(state, setLayout, flip);
    const events = new MutationObserver(localize);
    events.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
        attributeFilter: [ "title", "aria-label", "placeholder" ]
    });
    localize();
    connectSSE();
}

startDemo();
