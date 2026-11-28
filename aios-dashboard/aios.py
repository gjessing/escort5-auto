#!/usr/bin/env python3
"""AIOS-dashboard: kortlægger din Claude-opsætning og tegner den som bobler.

Kør:  python3 aios.py            (laver aios.html ved siden af scriptet og åbner den)
      python3 aios.py --no-open  (laver kun filen)

Scriptet læser kun. Det ændrer ingenting og sender intet på nettet.
Hemmeligheder (API-nøgler, tokens, env-værdier) bliver aldrig læst ud i siden:
for MCP-servere vises kun navn og type, og .env-filer åbnes slet ikke.
"""
import json
import os
import re
import subprocess
import sys
import webbrowser
from datetime import datetime
from pathlib import Path

HOME = Path.home()
CLAUDE = HOME / ".claude"

# Mapper hvor dine projekter ligger. Tilføj gerne flere.
PROJECT_ROOTS = [
    HOME / "Projects",
    HOME / "Documents",
    HOME / "Desktop",
]
MAX_DEPTH = 4
SKIP_DIRS = {"node_modules", ".git", "vendor", ".venv", "venv", "__pycache__",
             "Library", ".Trash", "dist", "build", ".next", ".cache"}


def read(path, limit=200_000):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def load_json(path):
    try:
        return json.loads(read(path, 20_000_000) or "null")
    except (ValueError, TypeError):
        return None


def frontmatter(text):
    """name/description fra YAML-frontmatter (enkel parser, ingen afhængigheder)."""
    out = {}
    m = re.match(r"^---\s*\n(.*?)\n---", text, re.S)
    if not m:
        return out
    for line in m.group(1).splitlines():
        kv = re.match(r"^(name|description):\s*(.*)$", line)
        if kv:
            out[kv.group(1)] = kv.group(2).strip().strip("'\"")
    return out


def first_line(text):
    body = re.sub(r"^---\s*\n.*?\n---\s*\n", "", text, flags=re.S)
    for line in body.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:160]
    return ""


def short(path):
    p = str(path)
    return "~" + p[len(str(HOME)):] if p.startswith(str(HOME)) else p


def walk_projects():
    """Projektmapper med .claude/, CLAUDE.md eller .mcp.json, ned til MAX_DEPTH."""
    found = set()
    for root in PROJECT_ROOTS:
        if not root.is_dir():
            continue
        base_depth = len(root.parts)
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                depth = len(Path(dirpath).parts) - base_depth
                dirnames[:] = [d for d in dirnames
                               if d not in SKIP_DIRS and (not d.startswith(".") or d == ".claude")]
                if depth >= MAX_DEPTH:
                    dirnames[:] = [d for d in dirnames if d == ".claude"]
                if ("CLAUDE.md" in filenames or ".mcp.json" in filenames
                        or ".claude" in dirnames):
                    found.add(Path(dirpath))
        except PermissionError:
            continue
    found.discard(HOME)
    return sorted(found)


def item(name, desc="", where="", group=""):
    return {"name": name, "desc": desc, "where": short(where) if where else "", "group": group}


# ---------- samlere ----------

def skills_in(folder, group):
    out = []
    for md in sorted(Path(folder).glob("*/SKILL.md")):
        fm = frontmatter(read(md, 8000))
        out.append(item(fm.get("name") or md.parent.name, fm.get("description", ""), md, group))
    return out


def collect_skills(projects, plugin_dirs):
    out = skills_in(CLAUDE / "skills", "Dine egne")
    for pdir, pname in plugin_dirs:
        out += skills_in(pdir / "skills", f"Plugin: {pname}")
    for proj in projects:
        out += skills_in(proj / ".claude" / "skills", f"Projekt: {proj.name}")
    return out


def collect_commands(projects, plugin_dirs):
    out = []
    sources = [(CLAUDE / "commands", "Dine egne")]
    sources += [(p / "commands", f"Plugin: {n}") for p, n in plugin_dirs]
    sources += [(p / ".claude" / "commands", f"Projekt: {p.name}") for p in projects]
    for folder, group in sources:
        for md in sorted(Path(folder).rglob("*.md")) if Path(folder).is_dir() else []:
            text = read(md, 8000)
            fm = frontmatter(text)
            out.append(item("/" + md.stem, fm.get("description") or first_line(text), md, group))
    return out


def collect_agents(projects, plugin_dirs):
    out = []
    sources = [(CLAUDE / "agents", "Dine egne")]
    sources += [(p / "agents", f"Plugin: {n}") for p, n in plugin_dirs]
    sources += [(p / ".claude" / "agents", f"Projekt: {p.name}") for p in projects]
    for folder, group in sources:
        for md in sorted(Path(folder).glob("*.md")) if Path(folder).is_dir() else []:
            fm = frontmatter(read(md, 8000))
            out.append(item(fm.get("name") or md.stem, fm.get("description", ""), md, group))
    return out


def collect_rules(projects):
    out = []
    for f in [CLAUDE / "CLAUDE.md"] + sorted((CLAUDE / "rules").glob("*.md")):
        if f.is_file():
            out.append(item(f.name, first_line(read(f, 8000)), f, "Globale"))
    for proj in projects:
        for name in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md"):
            f = proj / name
            if f.is_file():
                out.append(item(f"{proj.name}/{name}", first_line(read(f, 8000)), f, "Projekter"))
        for f in sorted((proj / ".claude" / "rules").glob("*.md")):
            out.append(item(f"{proj.name}: {f.stem}", first_line(read(f, 8000)), f, "Projekter"))
    return out


def mcp_kind(cfg):
    """Kun type og program/vært. Aldrig args, env eller headers (kan indeholde nøgler)."""
    if not isinstance(cfg, dict):
        return ""
    if cfg.get("url"):
        host = re.sub(r"^[a-z]+://", "", str(cfg["url"])).split("/")[0]
        return f"{cfg.get('type', 'http')} · {host}"
    if cfg.get("command"):
        return f"stdio · {Path(str(cfg['command'])).name}"
    return str(cfg.get("type", ""))


def collect_mcps(projects, plugin_dirs):
    out, seen = [], set()

    def add(servers, group, where):
        if not isinstance(servers, dict):
            return
        for name, cfg in servers.items():
            key = (name, group)
            if key not in seen:
                seen.add(key)
                out.append(item(name, mcp_kind(cfg), where, group))

    cj = HOME / ".claude.json"
    data = load_json(cj) or {}
    add(data.get("mcpServers"), "Claude Code (global)", cj)
    for ppath, pdata in (data.get("projects") or {}).items():
        if isinstance(pdata, dict):
            add(pdata.get("mcpServers"), f"Projekt: {Path(ppath).name}", cj)
    for f in (CLAUDE / "settings.json", CLAUDE / "settings.local.json"):
        add((load_json(f) or {}).get("mcpServers"), "Claude Code (global)", f)
    desktop = HOME / "Library/Application Support/Claude/claude_desktop_config.json"
    add((load_json(desktop) or {}).get("mcpServers"), "Claude Desktop", desktop)
    for proj in projects:
        f = proj / ".mcp.json"
        add((load_json(f) or {}).get("mcpServers"), f"Projekt: {proj.name}", f)
    for pdir, pname in plugin_dirs:
        f = pdir / ".mcp.json"
        add((load_json(f) or {}).get("mcpServers") or load_json(f), f"Plugin: {pname}", f)
    return out


def collect_plugins():
    """Installerede plugins. Returnerer (items, [(mappe, navn)])."""
    out, dirs = [], []
    data = load_json(CLAUDE / "plugins" / "installed_plugins.json") or {}
    plugins = data.get("plugins", data) if isinstance(data, dict) else {}
    for key, entries in (plugins or {}).items():
        entries = entries if isinstance(entries, list) else [entries]
        for e in entries:
            if not isinstance(e, dict):
                continue
            path = Path(e.get("installPath", "")) if e.get("installPath") else None
            version = e.get("version", "")
            name = key.split("@")[0]
            desc = ""
            if path:
                manifest = load_json(path / ".claude-plugin" / "plugin.json") or {}
                desc = manifest.get("description", "")
                dirs.append((path, name))
            out.append(item(name, f"{desc} {('v' + version) if version else ''}".strip(),
                            path or "", key.split("@")[1] if "@" in key else "Plugins"))
    return out, dirs


def collect_hooks(plugin_dirs):
    out = []
    for f in (CLAUDE / "settings.json", CLAUDE / "settings.local.json"):
        hooks = (load_json(f) or {}).get("hooks") or {}
        for event, entries in hooks.items() if isinstance(hooks, dict) else []:
            for e in entries if isinstance(entries, list) else []:
                matcher = e.get("matcher", "") if isinstance(e, dict) else ""
                for h in (e.get("hooks", []) if isinstance(e, dict) else []):
                    cmd = str(h.get("command", "")) if isinstance(h, dict) else ""
                    prog = Path(cmd.split()[0]).name if cmd.split() else ""
                    out.append(item(f"{event}{' · ' + matcher if matcher else ''}", prog, f, "Settings"))
    for pdir, pname in plugin_dirs:
        if (pdir / "hooks" / "hooks.json").is_file():
            out.append(item(pname, "hooks fra plugin", pdir / "hooks" / "hooks.json", "Plugins"))
    return out


def collect_memory():
    out = []
    for md in sorted((CLAUDE / "projects").glob("*/memory/**/*.md")):
        proj = md.relative_to(CLAUDE / "projects").parts[0]
        proj = re.sub(r"^-Users-[^-]+-", "", proj).replace("-", "/")
        out.append(item(md.stem, first_line(read(md, 4000)), md, proj or "Hukommelse"))
    for md in sorted((CLAUDE / "memory").glob("**/*.md")):
        out.append(item(md.stem, first_line(read(md, 4000)), md, "Global"))
    return out


def collect_routines():
    out = []
    try:
        cron = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=5)
        for line in cron.stdout.splitlines():
            line = line.strip()
            if line and not line.startswith("#") and not re.match(r"^\w+=", line):
                parts = line.split(None, 5)
                sched = " ".join(parts[:5]) if len(parts) > 5 else ""
                cmd = parts[5] if len(parts) > 5 else line
                out.append(item(Path(cmd.split()[0]).name, f"{sched} · {cmd[:120]}", "crontab", "cron"))
    except (OSError, subprocess.SubprocessError):
        pass
    for plist in sorted((HOME / "Library" / "LaunchAgents").glob("*.plist")):
        if plist.name.startswith(("com.apple.", "com.google.keystone", "com.microsoft.")):
            continue
        out.append(item(plist.stem, "LaunchAgent", plist, "LaunchAgents"))
    for f in sorted((CLAUDE / "scheduled-tasks").glob("*")) if (CLAUDE / "scheduled-tasks").is_dir() else []:
        out.append(item(f.stem, "Claude scheduled task", f, "Claude"))
    return out


def collect_todos(projects):
    out = []
    for f in sorted((CLAUDE / "todos").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        for t in load_json(f) or []:
            if isinstance(t, dict) and t.get("status") in ("pending", "in_progress"):
                out.append(item(str(t.get("content", ""))[:120], t["status"], f, "Claude Code"))
    for proj in projects:
        for name in ("TODO.md", "todo.md", "TODO.txt"):
            f = proj / name
            for line in read(f, 100_000).splitlines() if f.is_file() else []:
                m = re.match(r"^\s*[-*]\s*\[ \]\s*(.+)", line)
                if m:
                    out.append(item(m.group(1)[:120], "", f, f"Projekt: {proj.name}"))
    return out


def gather():
    projects = walk_projects()
    plugins, plugin_dirs = collect_plugins()
    categories = [
        ("skills", "Skills", "✦", collect_skills(projects, plugin_dirs)),
        ("commands", "Kommandoer", "/", collect_commands(projects, plugin_dirs)),
        ("agents", "Agenter", "◎", collect_agents(projects, plugin_dirs)),
        ("rules", "Regler", "⚖", collect_rules(projects)),
        ("memory", "Hukommelse", "◉", collect_memory()),
        ("mcps", "MCP'er", "⏚", collect_mcps(projects, plugin_dirs)),
        ("plugins", "Plugins", "⧉", plugins),
        ("hooks", "Hooks", "↯", collect_hooks(plugin_dirs)),
        ("routines", "Rutiner", "⏰", collect_routines()),
        ("todos", "To-do", "☑", collect_todos(projects)),
    ]
    return {
        "generated": datetime.now().strftime("%d.%m.%Y kl. %H:%M"),
        "projects": [short(p) for p in projects],
        "categories": [{"id": i, "title": t, "icon": ic, "items": its} for i, t, ic, its in categories],
    }


def main():
    here = Path(__file__).resolve().parent
    template = here / "aios_template.html"
    out = here / "aios.html"
    data = gather()
    html = read(template, 5_000_000)
    if "/*__DATA__*/" not in html:
        sys.exit(f"Fandt ikke skabelonen {template}")
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    out.write_text(html.replace("/*__DATA__*/null", payload), encoding="utf-8")
    print(f"AIOS-dashboard skrevet til {out}")
    for c in data["categories"]:
        print(f"  {c['title']:<12} {len(c['items'])}")
    if "--no-open" not in sys.argv:
        webbrowser.open(out.as_uri())


if __name__ == "__main__":
    main()
