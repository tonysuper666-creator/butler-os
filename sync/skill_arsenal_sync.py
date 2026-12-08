#!/usr/bin/env python3
"""Skill 武器库同步器（TON-2716）：
1. 将 sync/skills/<name>/SKILL.md 四大核心实战 Skill 幂等创建/更新到 Multica Workspace；
2. 对 Multica 44 个工位执行精准补齐与增量绑定（绝不清空既有绑定）；
3. 将 Multica 全量 14 个 Skills + Studio 本机 fleet-butler（共 15 个 Skills）
   幂等同步至 6 台开发机（studio / oldmbp / winbox / newmbp / tonii / zenbook）的
   .claude/skills 与 .codex/skills（oldmbp 同步含 /Users/Shared/butler/skills 共享镜像）。
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import re
import subprocess
import sys
from typing import Any

SYNC_DIR = pathlib.Path(__file__).resolve().parent
if str(SYNC_DIR) not in sys.path:
    sys.path.insert(0, str(SYNC_DIR))

import relay_common as rc  # noqa: E402

LOCAL_SKILLS_DIR = SYNC_DIR / "skills"
CORE_FOUR_SKILLS = (
    "orbitapp-2-aesthetic",
    "fleet-computer-use",
    "cross-vendor-qa-rigor",
    "go-controller-zero-downtime",
    "multica-team-operating-rules",
)
FLEET_BUTLER_LOCAL = pathlib.Path.home() / ".claude" / "skills" / "fleet-butler" / "SKILL.md"

BUILDER_ROLES = {"Builder", "Expert", "Architect", "Burst", "Compute", "Coder", "Editor"}
QA_ROLES = {"QA", "Reviewer", "Release"}

BUILDER_ADDON_SKILLS = [
    "orbitapp-2-aesthetic",
    "fleet-computer-use",
    "go-controller-zero-downtime",
]
QA_ADDON_SKILLS = [
    "cross-vendor-qa-rigor",
    "fleet-computer-use",
    "orbitapp-2-aesthetic",
]
TEAM_BASE_PATCH_SKILLS = [
    "agent-browser",
    "ambitious-tasking",
    "multica-team-operating-rules",
    "ui-copy-zh",
]
RELEASE_OPUS_PATCH_SKILLS = [
    "release-checklist",
    "cross-vendor-qa-rigor",
    "ambitious-tasking",
    "multica-team-operating-rules",
]

REMOTE_HOSTS = [
    {"host": "oldmbp", "py": "/usr/bin/python3", "shared_mirror": True},
    {"host": "winbox", "py": "python", "shared_mirror": False},
    {"host": "newmbp", "py": "/usr/bin/python3", "shared_mirror": False},
    {"host": "tonii", "py": "python", "shared_mirror": False},
    {"host": "zenbook", "py": "python", "shared_mirror": False},
]


def parse_frontmatter(md_text: str) -> tuple[str, str]:
    """解析 SKILL.md 顶部的 YAML frontmatter name 与 description。"""
    m = re.match(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n", md_text)
    if not m:
        raise ValueError("SKILL.md 缺少标准 YAML frontmatter (--- ... ---)")
    block = m.group(1)
    name = ""
    desc = ""
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if line.startswith("name:"):
            name = line.split(":", 1)[1].strip().strip('"').strip("'")
        elif line.startswith("description:"):
            val = line.split(":", 1)[1].strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                try:
                    val = json.loads(val) if val.startswith('"') else val[1:-1]
                except Exception:
                    val = val[1:-1]
            desc = val
    if not name or not desc:
        raise ValueError(f"SKILL.md frontmatter 缺少 name 或 description (name={name!r})")
    return name, desc


def ensure_frontmatter(name: str, description: str, content: str) -> str:
    """确保落盘的 SKILL.md 顶部具备标准 YAML frontmatter，兼容 Claude Code 与 Codex CLI。"""
    stripped = content.lstrip()
    if stripped.startswith("---\n") or stripped.startswith("---\r\n"):
        return content if content.endswith("\n") else content + "\n"
    desc_clean = re.sub(r"\s+", " ", (description or "").strip())
    header = f"---\nname: {name}\ndescription: {json.dumps(desc_clean, ensure_ascii=False)}\n---\n\n"
    body = content.strip() + "\n"
    return header + body


def sync_multica_skills(dry_run: bool = False) -> dict[str, Any]:
    """第 1 步：将 sync/skills 下 4 个核心实战 Skill 幂等同步至 Multica Workspace。"""
    existing_list = rc.mc("skill", "list") or []
    by_name: dict[str, list[dict]] = {}
    for s in existing_list:
        by_name.setdefault(s["name"], []).append(s)

    actions = []
    for sk_name in CORE_FOUR_SKILLS:
        md_path = LOCAL_SKILLS_DIR / sk_name / "SKILL.md"
        if not md_path.is_file():
            raise FileNotFoundError(f"未找到本地 Skill 文件: {md_path}")
        raw_md = md_path.read_text(encoding="utf-8")
        fm_name, fm_desc = parse_frontmatter(raw_md)
        if fm_name != sk_name:
            raise ValueError(f"{md_path} frontmatter name={fm_name!r} 与目录名 {sk_name!r} 不一致")

        matches = by_name.get(sk_name) or []
        if not matches:
            if dry_run:
                actions.append({"name": sk_name, "action": "would_create", "bytes": len(raw_md.encode("utf-8"))})
            else:
                created = rc.mc(
                    "skill",
                    "create",
                    "--name",
                    sk_name,
                    "--description",
                    fm_desc,
                    "--content-file",
                    str(md_path),
                )
                actions.append({
                    "name": sk_name,
                    "id": created.get("id"),
                    "action": "created",
                    "revision": created.get("revision"),
                    "bytes": len(raw_md.encode("utf-8")),
                })
        else:
            target = matches[0]
            sid = target["id"]
            cur = rc.mc("skill", "get", sid, "--with-content")
            same_content = (cur.get("content") or "") == raw_md
            same_desc = (cur.get("description") or "") == fm_desc
            if same_content and same_desc:
                actions.append({
                    "name": sk_name,
                    "id": sid,
                    "action": "unchanged",
                    "revision": cur.get("revision"),
                    "bytes": len(raw_md.encode("utf-8")),
                })
            elif dry_run:
                actions.append({"name": sk_name, "id": sid, "action": "would_update", "bytes": len(raw_md.encode("utf-8"))})
            else:
                updated = rc.mc(
                    "skill",
                    "update",
                    sid,
                    "--base-revision",
                    str(cur["revision"]),
                    "--description",
                    fm_desc,
                    "--content-file",
                    str(md_path),
                )
                actions.append({
                    "name": sk_name,
                    "id": sid,
                    "action": "updated",
                    "revision": updated.get("revision"),
                    "bytes": len(raw_md.encode("utf-8")),
                })

    final_skills = rc.mc("skill", "list") or []
    return {
        "actions": actions,
        "workspace_skill_count": len(final_skills),
        "skills": {s["name"]: s["id"] for s in final_skills},
    }


def desired_incremental_skills_for_agent(agent_name: str) -> list[str]:
    """根据工位名计算需要增量补绑的 Skill 列表。"""
    wanted: list[str] = []
    if agent_name == "Release-Opus":
        wanted.extend(RELEASE_OPUS_PATCH_SKILLS)
    if agent_name in ("Lead-Hydrogen", "Builder-Neon-W"):
        wanted.extend(TEAM_BASE_PATCH_SKILLS)

    role_prefix = agent_name.split("-", 1)[0]
    if role_prefix in BUILDER_ROLES:
        wanted.extend(BUILDER_ADDON_SKILLS)
    if role_prefix in QA_ROLES:
        wanted.extend(QA_ADDON_SKILLS)

    deduped: list[str] = []
    seen: set[str] = set()
    for s in wanted:
        if s not in seen:
            seen.add(s)
            deduped.append(s)
    return deduped


def bind_agent_skills(skill_name_to_id: dict[str, str], dry_run: bool = False) -> list[dict[str, Any]]:
    """第 2 步：对全部 44 个工位执行幂等增量绑定（multica agent skills add）。"""
    agents = sorted(rc.mc("agent", "list") or [], key=lambda x: x.get("name", ""))
    report_rows: list[dict[str, Any]] = []

    for ag in agents:
        aid = ag["id"]
        aname = ag["name"]
        cur_list = rc.mc("agent", "skills", "list", aid) or []
        before_names = sorted(s["name"] for s in cur_list)
        before_set = set(before_names)

        wanted = desired_incremental_skills_for_agent(aname)
        missing = [s for s in wanted if s not in before_set]

        if missing and not dry_run:
            missing_ids = []
            for s in missing:
                if s not in skill_name_to_id:
                    raise KeyError(f"Workspace 中不存在待绑定 Skill: {s}")
                missing_ids.append(skill_name_to_id[s])
            rc.mc("agent", "skills", "add", aid, "--skill-ids", ",".join(missing_ids))
            after_list = rc.mc("agent", "skills", "list", aid) or []
            after_names = sorted(s["name"] for s in after_list)
        else:
            after_names = sorted(before_set | set(missing)) if dry_run else before_names

        report_rows.append({
            "id": aid,
            "name": aname,
            "before_count": len(before_names),
            "after_count": len(after_names),
            "added": missing,
            "after_skills": after_names,
        })
    return report_rows


def build_skill_bundle() -> list[dict[str, Any]]:
    """构建全量 15 个 Skills 的同步载荷（Multica 14 个 + Studio 本机 fleet-butler）。"""
    ws_skills = sorted(rc.mc("skill", "list") or [], key=lambda x: x.get("name", ""))
    bundle: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    for s in ws_skills:
        detail = rc.mc("skill", "get", s["id"], "--with-content")
        name = detail["name"]
        desc = detail.get("description") or ""
        raw_content = detail.get("content") or ""
        md_text = ensure_frontmatter(name, desc, raw_content)
        extra_files = []
        for f in detail.get("files") or []:
            rel_path = (f.get("path") or "").strip().lstrip("/\\")
            if rel_path and ".." not in rel_path.split("/") and ".." not in rel_path.split("\\"):
                extra_files.append({"path": rel_path, "content": f.get("content") or ""})
        bundle.append({
            "name": name,
            "skill_md": md_text,
            "extra_files": extra_files,
            "preserve_if_official_gt": 10000 if name == "agent-browser" else 0,
        })
        seen_names.add(name)

    if "fleet-butler" not in seen_names:
        if not FLEET_BUTLER_LOCAL.is_file():
            raise FileNotFoundError(f"未找到 Studio 本机 fleet-butler Skill: {FLEET_BUTLER_LOCAL}")
        fb_raw = FLEET_BUTLER_LOCAL.read_text(encoding="utf-8")
        fb_name, fb_desc = parse_frontmatter(fb_raw)
        bundle.append({
            "name": fb_name,
            "skill_md": ensure_frontmatter(fb_name, fb_desc, fb_raw),
            "extra_files": [],
            "preserve_if_official_gt": 0,
        })

    return sorted(bundle, key=lambda x: x["name"])


REMOTE_INSTALLER_CODE = r'''
import base64
import json
import os
import pathlib
import sys

payload = json.loads(base64.b64decode("__PAYLOAD_B64__").decode("utf-8"))
bundle = payload["bundle"]
shared_mirror = bool(payload.get("shared_mirror"))
dry_run = bool(payload.get("dry_run"))

home = pathlib.Path.home()
targets = [
    ("claude", home / ".claude" / "skills", False),
    ("codex", home / ".codex" / "skills", False),
]

notes = []
if shared_mirror and sys.platform == "darwin":
    targets.append(("shared", pathlib.Path("/Users/Shared/butler/skills"), True))
    team_home = pathlib.Path("/Users/team")
    if team_home.exists():
        if os.access(team_home, os.W_OK | os.X_OK):
            targets.append(("team_claude", team_home / ".claude" / "skills", False))
            targets.append(("team_codex", team_home / ".codex" / "skills", False))
        else:
            import subprocess as _sp
            if not dry_run:
                _rc = _sp.run(
                    [
                        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "team-local",
                        "mkdir -p ~/.claude/skills ~/.codex/skills && cp -R /Users/Shared/butler/skills/* ~/.claude/skills/ && cp -R /Users/Shared/butler/skills/* ~/.codex/skills/",
                    ],
                    capture_output=True, text=True, timeout=20,
                )
                if _rc.returncode == 0:
                    notes.append("已通过本机 team-local SSH 将 15 个 Skills 直推至 /Users/team/.claude/skills 与 /Users/team/.codex/skills")
                else:
                    notes.append("/Users/team 权限为 0700，已同步至 /Users/Shared/butler/skills 共享镜像")
            else:
                notes.append("[dry-run] 将通过 team-local SSH 同步至 /Users/team/.claude/skills 与 .codex/skills")


def write_text_atomic(dest: pathlib.Path, content: str, world_readable: bool) -> str:
    data = content.encode("utf-8")
    if dest.is_file():
        try:
            if dest.read_bytes() == data:
                if world_readable:
                    os.chmod(dest, 0o644)
                return "unchanged"
        except OSError:
            pass
    if dry_run:
        return "would_write"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if world_readable:
        try:
            os.chmod(dest.parent, 0o755)
        except OSError:
            pass
    tmp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    if world_readable:
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
    tmp.replace(dest)
    return "written"


result = {"home": str(home), "targets": {}, "notes": notes}
for label, root, world_readable in targets:
    if not dry_run:
        root.mkdir(parents=True, exist_ok=True)
        if world_readable:
            try:
                os.chmod(root, 0o755)
            except OSError:
                pass
    stats = {"root": str(root), "written": 0, "unchanged": 0, "preserved_official": 0, "verified": 0}
    for item in bundle:
        sk_dir = root / item["name"]
        sk_md = sk_dir / "SKILL.md"
        thresh = int(item.get("preserve_if_official_gt") or 0)
        if thresh > 0 and sk_md.is_file() and sk_md.stat().st_size >= thresh:
            stats["preserved_official"] += 1
        else:
            st = write_text_atomic(sk_md, item["skill_md"], world_readable)
            if st in ("written", "would_write"):
                stats["written"] += 1
            else:
                stats["unchanged"] += 1
        for ef in item.get("extra_files") or []:
            ef_path = sk_dir / ef["path"]
            write_text_atomic(ef_path, ef["content"], world_readable)
        if dry_run or (sk_md.is_file() and sk_md.stat().st_size > 40):
            stats["verified"] += 1
    result["targets"][label] = stats

print(json.dumps(result, ensure_ascii=False))
'''


def _run_installer_script(script_code: str, remote_host: str | None = None, remote_py: str = "python3") -> dict[str, Any]:
    if remote_host is None:
        cmd = [sys.executable, "-"]
    else:
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=10",
            remote_host,
            f"{remote_py} -",
        ]
    r = subprocess.run(
        cmd,
        input=script_code,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError(f"host={remote_host or 'studio'} exit={r.returncode} stderr={r.stderr.strip()[:300]}")
    lines = [ln.strip() for ln in (r.stdout or "").splitlines() if ln.strip().startswith("{")]
    if not lines:
        raise RuntimeError(f"host={remote_host or 'studio'} 未返回有效 JSON: {r.stdout[:240]}")
    return json.loads(lines[-1])


def sync_six_hosts(bundle: list[dict[str, Any]], dry_run: bool = False) -> dict[str, Any]:
    """第 3 步：在 Studio 本机与 5 台远端开发机幂等落盘 .claude/skills 与 .codex/skills。"""
    host_reports: dict[str, Any] = {}

    # 1. Studio 本机
    local_payload = base64.b64encode(
        json.dumps({"bundle": bundle, "shared_mirror": False, "dry_run": dry_run}, ensure_ascii=False).encode("utf-8")
    ).decode("ascii")
    host_reports["studio"] = _run_installer_script(
        REMOTE_INSTALLER_CODE.replace("__PAYLOAD_B64__", local_payload),
        remote_host=None,
    )

    # 2. 其余 5 台开发机
    for item in REMOTE_HOSTS:
        host = item["host"]
        payload_b64 = base64.b64encode(
            json.dumps(
                {"bundle": bundle, "shared_mirror": item["shared_mirror"], "dry_run": dry_run},
                ensure_ascii=False,
            ).encode("utf-8")
        ).decode("ascii")
        code = REMOTE_INSTALLER_CODE.replace("__PAYLOAD_B64__", payload_b64)
        host_reports[host] = _run_installer_script(code, remote_host=host, remote_py=item["py"])

    return {
        "skill_count": len(bundle),
        "skill_names": [b["name"] for b in bundle],
        "hosts": host_reports,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Multica Skill 武器库与六机双端全量同步工具")
    parser.add_argument("--dry-run", action="store_true", help="仅预演变更，不实际写入")
    parser.add_argument("--report-json", type=str, default="", help="可选：输出完整同步核验 JSON 报告路径")
    args = parser.parse_args()

    rc.log("[1/3] 同步四大核心实战 Skill 至 Multica Workspace...")
    step1 = sync_multica_skills(dry_run=args.dry_run)
    for act in step1["actions"]:
        rc.log(f"  - {act['name']}: {act['action']} (id={act.get('id', '-')}, bytes={act['bytes']})")
    rc.log(f"  Workspace Skills 总数: {step1['workspace_skill_count']}")

    rc.log("[2/3] 核对并增量补齐 44 个工位的 Skill 绑定...")
    step2 = bind_agent_skills(step1["skills"], dry_run=args.dry_run)
    changed_agents = [r for r in step2 if r["added"]]
    zero_after = [r["name"] for r in step2 if r["after_count"] == 0]
    rc.log(f"  已扫描 {len(step2)} 个工位，本次增量补绑 {len(changed_agents)} 个工位，绑定后 0-skill 工位数: {len(zero_after)}")

    rc.log("[3/3] 跨 6 台开发机双端 (.claude/skills + .codex/skills) 落盘同步...")
    bundle = build_skill_bundle()
    step3 = sync_six_hosts(bundle, dry_run=args.dry_run)
    for host, hrep in step3["hosts"].items():
        summary = ", ".join(
            f"{k}:{v['verified']}/{step3['skill_count']}(w={v['written']},u={v['unchanged']},p={v['preserved_official']})"
            for k, v in hrep["targets"].items()
        )
        rc.log(f"  - {host} ({hrep['home']}): {summary}")
        for note in hrep.get("notes") or []:
            rc.log(f"    note: {note}")

    full_report = {
        "timestamp": rc.iso_now(),
        "dry_run": args.dry_run,
        "multica_skills": step1,
        "agent_bindings": step2,
        "host_sync": step3,
    }
    if args.report_json:
        out_path = pathlib.Path(args.report_json)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8")
        rc.log(f"完整 JSON 报告已写入: {out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
