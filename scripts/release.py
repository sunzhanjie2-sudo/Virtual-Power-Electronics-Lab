"""Prepare release metadata from the project tree, then publish it after a successful build."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
HISTORY = Path("sampling/assets/release_history.json")
CHANGELOG = Path("CHANGELOG.md")
GROUPS = (("added", "新增"), ("modified", "修改"), ("removed", "删除"))


def snapshot(root):
    files = [
        p
        for p in root.iterdir()
        if p.is_file()
        and (
            p.suffix.lower() in {".py", ".md", ".ps1", ".toml"}
            or p.name in {".gitignore", "requirements.txt"}
        )
    ]
    for directory in ("sampling", "scripts", "tests", "示例"):
        files.extend(p for p in (root / directory).rglob("*") if p.is_file())
    hashes = {}
    for path in files:
        rel = path.relative_to(root)
        if rel in (HISTORY, CHANGELOG) or path.is_symlink() or path.suffix.lower() in (".pyc", ".pyo"):
            continue
        if any(part in {"__pycache__", ".pytest_cache", ".ruff_cache"} for part in rel.parts):
            continue
        with path.open("rb") as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        hashes[rel.as_posix()] = digest.hexdigest()
    return dict(sorted(hashes.items()))


def fingerprint(hashes):
    canonical = json.dumps(hashes, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def version_parts(version):
    if not isinstance(version, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version
    ):
        raise ValueError(f"无效的软件版本号 {version!r}，需要主版本.次版本.修订号。")
    parts = tuple(map(int, version.split(".")))
    if max(parts) > 65535:
        raise ValueError("Windows 文件版本号的每一段均须小于 65536。")
    return parts


def next_version(version, bump):
    parts = list(version_parts(version))
    index = ("major", "minor", "patch").index(bump)
    parts[index] += 1
    parts[index + 1 :] = [0] * (2 - index)
    value = ".".join(map(str, parts))
    version_parts(value)
    return value


def read_history(path):
    record = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(record, dict) or record.get("format") != 1 or not record.get("releases"):
        raise ValueError(f"无法读取发布记录 {path}。")
    entries = record["releases"]
    versions = [version_parts(entry["version"]) for entry in entries]
    if versions != sorted(set(versions), reverse=True):
        raise ValueError("发布记录的版本号应唯一，并按从新到旧排列。")
    if fingerprint(record["snapshot"]) != entries[0]["source_sha256"]:
        raise ValueError("当前版本的项目文件清单与登记指纹不一致。")
    return record


def differences(previous, current):
    return {
        "added": sorted(current.keys() - previous.keys()),
        "modified": sorted(k for k in current.keys() & previous.keys() if current[k] != previous[k]),
        "removed": sorted(previous.keys() - current.keys()),
    }


def auto_notes(files):
    notes = []
    for key, label in GROUPS:
        paths = files[key]
        if paths:
            names = "、".join(paths[:2])
            tail = f" 等 {len(paths)} 个文件" if len(paths) > 2 else ""
            notes.append(f"{label} {names}{tail}。")
    return notes


def plan(history, current, bump, notes, day):
    files = differences(history["snapshot"], current)
    if not any(files.values()):
        return history
    notes = [line.strip() for note in notes for line in note.splitlines() if line.strip()]
    entry = {
        "version": next_version(history["releases"][0]["version"], bump),
        "date": day,
        "notes": notes or auto_notes(files),
        "files": files,
        "source_sha256": fingerprint(current),
    }
    return {"format": 1, "releases": [entry, *history["releases"]], "snapshot": current}


def markdown(history):
    lines = ["# 虚拟电力电子实验室更新日志", ""]
    for entry in history["releases"]:
        baseline = " · 基线登记" if entry.get("baseline") else ""
        lines.extend([f"## v{entry['version']} · {entry['date']}{baseline}", ""])
        for note in entry["notes"]:
            lines.append(f"- {note}")
        lines.append("")
        if any(entry["files"].values()):
            lines.extend(["### 变更文件", ""])
            for key, label in GROUPS:
                paths = entry["files"][key]
                if paths:
                    lines.append(f"- {label}（{len(paths)}）　" + "、".join(f"`{p}`" for p in paths))
            lines.append("")
    return "\n".join(lines)


def win_resource(version):
    numbers = (*version_parts(version), 0)
    return f"""VSVersionInfo(
    ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0,
                      OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[
        StringFileInfo([StringTable('080404b0', [
            StringStruct('FileDescription', '虚拟电力电子实验室'),
            StringStruct('ProductName', '虚拟电力电子实验室'),
            StringStruct('OriginalFilename', '虚拟电力电子实验室.exe'),
            StringStruct('FileVersion', '{version}'),
            StringStruct('ProductVersion', '{version}')
        ])]),
        VarFileInfo([VarStruct('Translation', [2052, 1200])])
    ])
"""


def write_if_changed(path, text):
    data = text.encode("utf-8")
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".release-", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def history_text(history):
    return json.dumps(history, indent=2, ensure_ascii=False) + "\n"


def prepare(root, stage, bump, notes, day):
    history = read_history(root / HISTORY)
    candidate = plan(history, snapshot(root), bump, notes, day)
    version = candidate["releases"][0]["version"]
    write_if_changed(stage / HISTORY.name, history_text(candidate))
    write_if_changed(stage / "version_info.txt", win_resource(version))
    print(f"已有版本 v{version}，重建时复用。" if candidate is history else f"本次构建 v{version}。")
    return candidate


def finish(root, stage, package):
    candidate = read_history(stage / HISTORY.name)
    history = read_history(root / HISTORY)
    if history != candidate and candidate["releases"][1:] != history["releases"]:
        raise ValueError("构建期间发布历史已更新，请重新构建。")
    if candidate["snapshot"] != snapshot(root):
        raise ValueError("构建期间项目文件已改变，请重新构建后登记。")
    bundled = package / "_internal" / HISTORY
    if bundled.read_bytes() != (stage / HISTORY.name).read_bytes():
        raise ValueError("发行包的更新记录与本次构建不一致。")
    log = markdown(candidate)
    write_if_changed(package / CHANGELOG, log)
    write_if_changed(root / HISTORY, history_text(candidate))
    write_if_changed(root / CHANGELOG, log)
    print(f"已核对 v{candidate['releases'][0]['version']}，更新记录在 {root / CHANGELOG}")


def main():
    parser = argparse.ArgumentParser(description="工作台软件版本管理")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="检查当前版本和待记录的文件变更")
    start = commands.add_parser("prepare", help="准备本次构建的版本和 Windows 属性")
    start.add_argument("--stage", type=Path, required=True)
    start.add_argument("--bump", choices=("major", "minor", "patch"), default="patch")
    start.add_argument("--note", action="append", default=[])
    publish = commands.add_parser("finish", help="核对发行包并登记成功构建")
    publish.add_argument("--stage", type=Path, required=True)
    publish.add_argument("--package", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
            prepare(ROOT, args.stage, args.bump, args.note, day)
        elif args.command == "finish":
            finish(ROOT, args.stage, args.package)
        else:
            history = read_history(ROOT / HISTORY)
            print(f"当前版本 v{history['releases'][0]['version']}")
            pending = differences(history["snapshot"], snapshot(ROOT))
            if not any(pending.values()):
                print("工作区与该版本一致。")
            for key, label in GROUPS:
                for path in pending[key]:
                    print(f"{label}  {path}")
    except (OSError, ValueError, KeyError) as exc:
        print(f"版本管理：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
