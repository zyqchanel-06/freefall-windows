#!/usr/bin/env python3
"""Generate the WiX v3 source (.wxs) for the Freefall Windows MSI installer.

The installer is built from the PyInstaller onedir tree (Freefall.exe plus
_internal\\). Every file becomes its own component whose GUID is derived
deterministically from its path relative to the dist root, so rebuilding the
same tree yields the same component GUIDs (needed for servicing and upgrades).
The ProductCode is derived from the version (fixed for a given version, new for
every release so MajorUpgrade works) and the UpgradeCode is fixed.

Only the Python standard library is used; see windows/build_msi.ps1 for the
full pipeline (download WiX, render this template, run candle + light).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import uuid
from pathlib import Path
from xml.sax.saxutils import quoteattr

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_DIR = SCRIPT_DIR.parent

PRODUCT_NAME = "Freefall"
MANUFACTURER = "Freefall"
UPGRADE_CODE_SEED = "freefall.windows.upgradecode.v1"
PRODUCT_CODE_SEED = "freefall.windows.productcode.v1"

GUID_START_SHORTCUT = "freefall.component.shortcut.startmenu"
GUID_DESKTOP_SHORTCUT = "freefall.component.shortcut.desktop"
GUID_PROGRAM_MENU_DIR = "freefall.component.programmenudir"


def stable_guid(seed: str) -> str:
    """Deterministic GUID string in braces, derived from *seed* with MD5."""
    digest = hashlib.md5(seed.encode("utf-8")).digest()
    return "{" + str(uuid.UUID(bytes=digest, version=3)).upper() + "}"


def normalize_version(raw: str) -> str:
    """Return the MSI ProductVersion (x.y.z); MSI ignores any suffix."""
    text = raw.strip()
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(.*)$", text)
    if not m:
        raise SystemExit(
            f"msi.py: version {raw!r} is not x.y.z; MSI needs numeric x.y.z, pass -Version x.y.z"
        )
    major, minor, build = (int(part) for part in m.groups()[:3])
    if major > 255 or minor > 255 or build > 65535:
        raise SystemExit(f"msi.py: version {raw!r} out of range (255.255.65535)")
    return f"{major}.{minor}.{build}"


def read_version() -> str:
    init = REPO_DIR / "src" / "freefall" / "__init__.py"
    if not init.is_file():
        raise SystemExit(f"msi.py: {init} not found; pass --version")
    m = re.search(r"""__version__\s*=\s*['"]([^'"]+)['"]""", init.read_text(encoding="utf-8"))
    if not m:
        raise SystemExit(f"msi.py: no __version__ in {init}; pass --version")
    return m.group(1)


def collect_files(dist: Path) -> list[str]:
    """Every regular file under *dist*, as casefold-sorted posix relative paths."""
    if not (dist / "Freefall.exe").is_file():
        raise SystemExit(f"msi.py: {dist} has no Freefall.exe - run windows/build.ps1 first")
    if not (dist / "_internal").is_dir():
        raise SystemExit(f"msi.py: {dist} has no _internal directory - expected a PyInstaller onedir build")
    rels = sorted(
        (p.relative_to(dist).as_posix() for p in dist.rglob("*") if p.is_file()),
        key=lambda s: (s.casefold(), s),
    )
    if not rels:
        raise SystemExit(f"msi.py: {dist} contains no files")
    return rels


def ids_for(rel: str) -> tuple[str, str]:
    """(ComponentId, FileId) for one file; Freefall.exe gets fixed ids."""
    if rel == "Freefall.exe":
        return "cmp_exe", "fil_exe"
    digest = hashlib.md5(("freefall.file." + rel.casefold()).encode("utf-8")).hexdigest()[:16]
    return f"cmp_{digest}", f"fil_{digest}"


def dir_id(rel: str) -> str:
    digest = hashlib.md5(("freefall.dir." + rel.casefold()).encode("utf-8")).hexdigest()[:12]
    return f"dir_{digest}"


def component_guid(rel: str) -> str:
    return stable_guid("freefall.component." + rel.casefold())


def render_install_files(dist: Path, rels: list[str]) -> tuple[list[str], list[str]]:
    """Return (<Component> lines for INSTALLDIR, component ids in order)."""
    files_by_dir: dict[str, list[str]] = {}
    subdirs: dict[str, set[str]] = {}
    for rel in rels:
        parts = rel.split("/")
        parent = "/".join(parts[:-1])
        files_by_dir.setdefault(parent, []).append(parts[-1])
        for depth in range(len(parts) - 1):
            subdirs.setdefault("/".join(parts[:depth]), set()).add("/".join(parts[: depth + 1]))

    lines: list[str] = []
    component_ids: list[str] = []
    pad = " " * 12

    def emit(rel_dir: str) -> None:
        for name in sorted(files_by_dir.get(rel_dir, []), key=lambda s: (s.casefold(), s)):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            cmp_id, fil_id = ids_for(rel)
            source = str(dist.joinpath(*rel.split("/")))
            lines.append(
                f"{pad}<Component Id={quoteattr(cmp_id)} Guid={quoteattr(component_guid(rel))} Win64=\"yes\">"
            )
            lines.append(
                f"{pad}  <File Id={quoteattr(fil_id)} KeyPath=\"yes\" Source={quoteattr(source)} />"
            )
            lines.append(f"{pad}</Component>")
            component_ids.append(cmp_id)
        for sub in sorted(subdirs.get(rel_dir, ()), key=lambda s: (s.casefold(), s)):
            name = sub.rsplit("/", 1)[-1]
            lines.append(f"{pad}<Directory Id={quoteattr(dir_id(sub))} Name={quoteattr(name)}>")
            emit(sub)
            lines.append(f"{pad}</Directory>")

    emit("")
    return lines, component_ids


def render_refs(component_ids: list[str]) -> list[str]:
    pad = " " * 6
    return [f"{pad}<ComponentRef Id={quoteattr(cid)} />" for cid in component_ids]


def check_unique(component_ids: list[str]) -> None:
    seen: set[str] = set()
    for cid in component_ids:
        if cid in seen:
            raise SystemExit(f"msi.py: duplicate component id {cid} - two files map to the same path")
        seen.add(cid)


def fill(template: str, values: dict[str, str]) -> str:
    out = template
    for key, value in values.items():
        out = out.replace(f"@@{key}@@", value)
    leftover = sorted(set(re.findall(r"@@[A-Z0-9_]+@@", out)))
    if leftover:
        raise SystemExit(f"msi.py: unresolved template placeholders: {', '.join(leftover)}")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the Freefall MSI WiX source")
    parser.add_argument("--dist", default=str(SCRIPT_DIR / "dist" / "Freefall"),
                        help="PyInstaller onedir output (default: windows/dist/Freefall)")
    parser.add_argument("--out", default=str(SCRIPT_DIR / "build" / "msi" / "Freefall.wxs"),
                        help="generated .wxs path")
    parser.add_argument("--template", default=str(SCRIPT_DIR / "installer" / "Freefall.wxs.in"))
    parser.add_argument("--icon", default=str(SCRIPT_DIR / "installer" / "freefall.ico"))
    parser.add_argument("--version", default="", help="default: __version__ from src/freefall/__init__.py")
    args = parser.parse_args(argv)

    dist = Path(args.dist).resolve()
    out = Path(args.out).resolve()
    template_path = Path(args.template).resolve()
    icon = Path(args.icon).resolve()
    if not template_path.is_file():
        raise SystemExit(f"msi.py: template not found: {template_path}")
    if not icon.is_file():
        raise SystemExit(f"msi.py: icon not found: {icon}")

    version = normalize_version(args.version or read_version())
    product_code = stable_guid(f"{PRODUCT_CODE_SEED}.{version}")
    upgrade_code = stable_guid(UPGRADE_CODE_SEED)

    rels = collect_files(dist)
    file_lines, component_ids = render_install_files(dist, rels)
    check_unique(component_ids)

    values = {
        "VERSION": version,
        "PRODUCT_CODE": product_code,
        "UPGRADE_CODE": upgrade_code,
        "MANUFACTURER": MANUFACTURER,
        "ICON_SOURCE": quoteattr(str(icon)),
        "INSTALL_FILES": "\n".join(file_lines),
        "COMPONENT_REFS_MAIN": "\n".join(render_refs(component_ids)),
        "GUID_START_SHORTCUT": stable_guid(GUID_START_SHORTCUT),
        "GUID_DESKTOP_SHORTCUT": stable_guid(GUID_DESKTOP_SHORTCUT),
        "GUID_PROGRAM_MENU_DIR": stable_guid(GUID_PROGRAM_MENU_DIR),
    }
    wxs = fill(template_path.read_text(encoding="utf-8"), values)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(wxs, encoding="utf-8", newline="\n")

    meta = {
        "product": PRODUCT_NAME,
        "version": version,
        "manufacturer": MANUFACTURER,
        "product_code": product_code,
        "upgrade_code": upgrade_code,
        "file_count": len(rels) + 0,
        "component_count": len(component_ids) + 3,
        "dist": str(dist),
        "wxs": str(out),
        "icon": str(icon),
    }
    meta_path = out.with_name(out.stem + ".meta.json")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")

    print(
        f"msi.py: {meta['file_count']} files, {meta['component_count']} components -> {out} "
        f"({out.stat().st_size} bytes), version {version}"
    )
    print(f"msi.py: ProductCode {product_code}, UpgradeCode {upgrade_code}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
