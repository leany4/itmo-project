"""Local version store for a Codex-driven writing workflow; no model/API calls."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil


FILES = {
    "topics": "topics.md", "facts": "facts.md", "explanation": "explanation.md",
    "story": "story-options.md", "plain": "script-plain.md",
    "humor": "script-humor.md", "final": "final.md",
}
STAGES = tuple(FILES)
SKILL_ROOT = Path(__file__).resolve().parents[1]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def json_write(path, value):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def entry():
    return {"revision": 0, "sha256": None, "status": "missing"}


class Run:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.state = json.loads((self.path / "state.json").read_text(encoding="utf-8"))
        if self.state.get("schema") != 1:
            raise ValueError("Unsupported state schema")

    @classmethod
    def init(cls, path, brief, mode="step"):
        path, brief = Path(path).resolve(), Path(brief).resolve()
        if mode not in ("step", "auto"):
            raise ValueError("Mode must be step or auto")
        if path.exists():
            raise ValueError("Run path already exists; use an unused path")
        if path.is_relative_to(SKILL_ROOT):
            raise ValueError("Keep run outputs outside the skill package")
        if not brief.is_file() or not brief.read_text(encoding="utf-8-sig").strip():
            raise ValueError("A nonempty brief file is required")
        content = brief.read_bytes()
        path.mkdir(parents=True)
        (path / "inputs").mkdir()
        (path / "brief.md").write_bytes(content)
        (path / "inputs" / "brief-original.md").write_bytes(content)
        shutil.copytree(SKILL_ROOT, path / "inputs" / "skill",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        manifest = {str(p.relative_to(path / "inputs" / "skill")).replace("\\", "/"): digest(p)
                    for p in (path / "inputs" / "skill").rglob("*") if p.is_file()}
        json_write(path / "inputs" / "skill-manifest.json", manifest)
        json_write(path / "state.json", {
            "schema": 1, "created_utc": now(), "mode": mode,
            "brief": entry(), "stages": {s: entry() for s in STAGES},
            "choices": {}, "approval": "pending", "events": [],
            "measurements": {"human_minutes": None, "waiting_minutes": None,
                             "cost": None, "measured_reading_seconds": None,
                             "model_snapshot": None},
        })
        run = cls(path)
        run.snapshot("brief", "codex", "Initial supplied brief", "current")
        run.save()
        return run

    def save(self):
        json_write(self.path / "state.json", self.state)

    def event(self, action, **details):
        self.state["events"].append({"utc": now(), "action": action, **details})

    def metadata(self, stage):
        return self.state["brief"] if stage == "brief" else self.state["stages"][stage]

    def file(self, stage):
        return self.path / ("brief.md" if stage == "brief" else FILES[stage])

    def invalidate_after(self, stage):
        affected = STAGES if stage == "brief" else STAGES[STAGES.index(stage) + 1:]
        for name in affected:
            meta = self.metadata(name)
            if meta["status"] != "missing":
                meta["status"] = "stale"
        for name in ("topics", "story"):
            if name == stage or name in affected:
                self.state["choices"].pop(name, None)
        self.state["approval"] = "pending"

    def snapshot(self, stage, actor, note, status):
        meta, path = self.metadata(stage), self.file(stage)
        if not path.is_file() or not path.read_text(encoding="utf-8-sig").strip():
            raise ValueError(f"Nonempty file required: {path.name}")
        revision = meta["revision"] + 1
        archive = self.path / "history" / stage / f"{revision:04d}.md"
        archive.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation prevents accidental replacement of recorded history.
        with archive.open("xb") as stream:
            stream.write(path.read_bytes())
        meta.update(revision=revision, sha256=digest(path), status=status,
                    archive=archive.relative_to(self.path).as_posix(), actor=actor)
        self.event("snapshot", stage=stage, revision=revision, actor=actor, note=note)

    def sync(self, exclude=None):
        """Archive edits, but do not endorse them or silently regenerate dependents."""
        for stage in ("brief",) + STAGES:
            meta = self.metadata(stage)
            if stage == exclude or meta["revision"] == 0:
                continue
            if digest(self.file(stage)) == meta["sha256"]:
                continue
            self.invalidate_after(stage)
            if not self.file(stage).is_file() or not self.file(stage).read_text(encoding="utf-8-sig").strip():
                meta.update(status="missing", sha256=digest(self.file(stage)))
                self.event("missing_or_empty", stage=stage)
            else:
                # Actor is unknown: a filesystem edit is not proof of a human decision.
                self.snapshot(stage, "external", "Detected file edit; review required", "edited")
        self.save()

    def check_inputs(self, stage):
        if self.state["brief"]["status"] != "current":
            raise ValueError("Read and accept the edited brief first")
        predecessors = STAGES[:STAGES.index(stage)]
        bad = [s for s in predecessors if self.metadata(s)["status"] != "current"]
        if bad:
            raise ValueError("Review/record inputs first: " + ", ".join(bad))
        required = [s for s in ("topics", "story") if s in predecessors]
        for source in required:
            if source not in self.state["choices"]:
                raise ValueError(f"Choose an option from {source} first")

    def record(self, stage, actor, note):
        self.sync(exclude=stage)
        self.check_inputs(stage)
        self.invalidate_after(stage)
        self.snapshot(stage, actor, note, "current")
        meta = self.metadata(stage)
        meta["basis"] = {"brief": self.state["brief"]["revision"], **{
            s: self.metadata(s)["revision"] for s in STAGES[:STAGES.index(stage)]}}
        meta["choices"] = {k: v["id"] for k, v in self.state["choices"].items()}
        self.save()

    def choose(self, stage, option, actor, note):
        self.sync()
        if self.metadata(stage)["status"] != "current":
            raise ValueError("Record the current option document before choosing")
        text = self.file(stage).read_text(encoding="utf-8-sig")
        prefix = "T" if stage == "topics" else "S"
        if not re.fullmatch(prefix + r"[1-9]\d*", option) or not re.search(
                r"^## " + re.escape(option) + r"(?:\s|$)", text, re.MULTILINE):
            raise ValueError("Option must match a heading such as '## T1' or '## S1'")
        previous = self.state["choices"].get(stage, {}).get("id")
        if previous != option:
            self.invalidate_after(stage)
        self.state["choices"][stage] = {"id": option, "actor": actor,
                                         "revision": self.metadata(stage)["revision"]}
        self.event("choose", stage=stage, option=option, actor=actor, note=note)
        self.save()

    def accept_brief(self, note):
        self.sync()
        if not self.file("brief").is_file() or not self.file("brief").read_text(encoding="utf-8-sig").strip():
            raise ValueError("Restore a nonempty brief first")
        self.state["brief"]["status"] = "current"
        self.event("accept_brief", note=note)
        self.save()

    def approve(self, note):
        self.sync()
        self.check_inputs("final")
        if self.metadata("final")["status"] != "current":
            raise ValueError("A current final is required")
        self.state["approval"] = "approved_by_user"
        self.event("approve", actor="human", note=note,
                   final_revision=self.metadata("final")["revision"])
        self.save()

    def status(self):
        # Read-only: status reports unobserved edits without accepting or archiving them.
        out = {"mode": self.state["mode"], "approval": self.state["approval"],
               "choices": self.state["choices"], "stages": {}, "unobserved_edits": []}
        for stage in ("brief",) + STAGES:
            meta = self.metadata(stage)
            if meta["revision"] and digest(self.file(stage)) != meta["sha256"]:
                out["unobserved_edits"].append(stage)
            if stage != "brief":
                out["stages"][stage] = {"status": meta["status"], "revision": meta["revision"]}
        out["brief_status"] = self.state["brief"]["status"]
        out["next"] = next((s for s in STAGES if self.metadata(s)["status"] != "current"), None)
        out["selection_required"] = next((s for s in ("topics", "story")
            if self.metadata(s)["status"] == "current" and s not in self.state["choices"]), None)
        return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("run")
    init.add_argument("--brief", required=True)
    init.add_argument("--mode", choices=("step", "auto"), default="step")
    for command in ("status", "sync", "record", "choose", "mode", "accept-brief", "approve"):
        cmd = sub.add_parser(command)
        cmd.add_argument("run")
        if command in ("record", "choose"):
            cmd.add_argument("stage", choices=STAGES if command == "record" else ("topics", "story"))
            cmd.add_argument("--actor", choices=("codex", "human"), required=True)
        if command == "choose":
            cmd.add_argument("option")
        if command == "mode":
            cmd.add_argument("value", choices=("step", "auto"))
        if command in ("record", "choose", "accept-brief", "approve"):
            cmd.add_argument("--note", required=True)
    args = parser.parse_args()
    try:
        if args.command == "init":
            run = Run.init(args.run, args.brief, args.mode)
        else:
            run = Run(args.run)
            if args.command == "sync":
                run.sync()
            elif args.command == "record":
                run.record(args.stage, args.actor, args.note)
            elif args.command == "choose":
                run.choose(args.stage, args.option, args.actor, args.note)
            elif args.command == "accept-brief":
                run.accept_brief(args.note)
            elif args.command == "approve":
                run.approve(args.note)
            elif args.command == "mode":
                run.sync()
                run.state["mode"] = args.value
                run.event("mode", value=args.value)
                run.save()
        print(json.dumps(run.status(), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, json.JSONDecodeError) as error:
        parser.exit(2, f"Error: {error}\n")


if __name__ == "__main__":
    main()
