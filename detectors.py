"""Detect local Steam/Proton games and compatible Heroic/Lutris prefixes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


@dataclass(frozen=True)
class GameInstall:
    name: str
    prefix: Path
    source: str
    app_id: Optional[str] = None
    game_dir: Optional[Path] = None
    icon: Optional[Path] = None
    compatdata: Optional[Path] = None
    steam_root: Optional[Path] = None
    proton_runner: Optional[Path] = None


def _steam_roots(home: Path) -> list[Path]:
    candidates = [
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / ".local" / "share" / "Steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
    ]
    roots: list[Path] = []
    for path in candidates:
        if path.is_dir():
            resolved = path.resolve()
            if resolved not in roots:
                roots.append(resolved)
    return roots


def _steam_libraries(root: Path) -> list[Path]:
    libraries = [root]
    config = root / "steamapps" / "libraryfolders.vdf"
    if config.is_file():
        try:
            text = config.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        for value in re.findall(r'"path"\s+"([^"]+)"', text):
            candidate = Path(value.replace("\\\\", "\\"))
            if candidate.is_dir():
                libraries.append(candidate)
    unique: dict[str, Path] = {}
    for library in libraries:
        unique.setdefault(str(library.resolve()), library.resolve())
    return list(unique.values())


def _vdf_value(text: str, key: str) -> Optional[str]:
    match = re.search(rf'"{re.escape(key)}"\s+"((?:[^"\\]|\\.)*)"', text, re.IGNORECASE)
    return match.group(1).replace(r"\"", '"') if match else None


def _steam_icons(roots: list[Path], app_id: str) -> Optional[Path]:
    candidates: list[Path] = []
    for root in roots:
        cache = root / "appcache" / "librarycache"
        if cache.is_dir():
            candidates.extend(cache.glob(f"{app_id}*"))
    candidates.sort(key=lambda path: (path.suffix.lower() != ".png", path.name))
    return next(
        (path for path in candidates if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg"}),
        None,
    )


def _configured_compat_tool(roots: list[Path], app_id: str) -> Optional[str]:
    pattern = re.compile(
        rf'"{re.escape(app_id)}"\s*\{{[^{{}}]*"name"\s+"([^"]+)"',
        re.IGNORECASE,
    )
    for root in roots:
        config = root / "config" / "config.vdf"
        if not config.is_file():
            continue
        try:
            match = pattern.search(config.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if match:
            return match.group(1)
    return None


def _proton_runner(roots: list[Path], app_id: str) -> Optional[Path]:
    libraries = [library for root in roots for library in _steam_libraries(root)]
    tool_name = _configured_compat_tool(roots, app_id)
    tool_key = re.sub(r"[^a-z0-9]", "", tool_name.casefold()) if tool_name else None
    candidates: list[tuple[float, Path]] = []
    for library in libraries:
        common = library / "steamapps" / "common"
        if not common.is_dir():
            continue
        try:
            folders = list(common.iterdir())
        except OSError:
            continue
        for folder in folders:
            if not folder.is_dir():
                continue
            normalized = re.sub(r"[^a-z0-9]", "", folder.name.casefold())
            if tool_key and normalized != tool_key:
                continue
            if not tool_key and not (normalized.startswith("proton") or normalized.startswith("geproton")):
                continue
            runner = folder / "proton"
            if runner.is_file():
                try:
                    candidates.append((folder.stat().st_mtime, runner.resolve()))
                except OSError:
                    candidates.append((0, runner.resolve()))
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    return candidates[0][1] if candidates else None


def _steam_games(home: Path) -> Iterable[GameInstall]:
    roots = _steam_roots(home)
    seen: set[tuple[str, str]] = set()
    for root in roots:
        for library in _steam_libraries(root):
            apps = library / "steamapps"
            try:
                manifests = sorted(apps.glob("appmanifest_*.acf"))
            except OSError:
                continue
            for manifest in manifests:
                app_id = manifest.stem.removeprefix("appmanifest_")
                if not app_id.isdigit():
                    continue
                manifest_text = ""
                try:
                    manifest_text = manifest.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                app_type = _vdf_value(manifest_text, "type")
                if app_type and app_type.casefold() in {"tool", "dlc"}:
                    continue
                name = _vdf_value(manifest_text, "name") or f"Steam App {app_id}"
                normalized_name = name.casefold()
                if (
                    normalized_name.startswith(("proton", "steam linux runtime"))
                    or normalized_name == "steamworks common redistributables"
                ):
                    continue
                install_dir = _vdf_value(manifest_text, "installdir")
                game_dir = apps / "common" / install_dir if install_dir else None
                if game_dir is None or not game_dir.is_dir():
                    continue
                compatdata = apps / "compatdata" / app_id
                prefix = compatdata / "pfx"
                marker = (app_id, str(game_dir.resolve()))
                if marker in seen:
                    continue
                seen.add(marker)
                yield GameInstall(
                    name=name,
                    prefix=prefix.resolve(),
                    source=f"Steam (AppID {app_id}; {library})",
                    app_id=app_id,
                    game_dir=game_dir.resolve() if game_dir and game_dir.is_dir() else None,
                    icon=_steam_icons(roots, app_id),
                    compatdata=compatdata,
                    steam_root=root,
                    proton_runner=_proton_runner(roots, app_id),
                )


def _prefixes_in(directory: Path, source: str, max_depth: int = 2) -> Iterable[GameInstall]:
    if not directory.is_dir():
        return
    queue = [(directory, 0)]
    while queue:
        current, depth = queue.pop(0)
        if (current / "drive_c").is_dir():
            yield GameInstall(current.name, current.resolve(), source)
            continue
        if depth < max_depth:
            try:
                queue.extend((child, depth + 1) for child in current.iterdir() if child.is_dir())
            except OSError:
                continue


def _other_prefixes(home: Path) -> Iterable[GameInstall]:
    roots = [
        (home / ".config" / "heroic" / "Prefixes", "Heroic"),
        (
            home / ".var" / "app" / "com.heroicgameslauncher.hgl" / "config" / "heroic" / "Prefixes",
            "Heroic",
        ),
        (home / ".local" / "share" / "lutris" / "prefixes", "Lutris"),
        (
            home / ".var" / "app" / "net.lutris.Lutris" / "data" / "lutris" / "prefixes",
            "Lutris",
        ),
        (home / ".wine", "Wine"),
    ]
    for directory, source in roots:
        if source == "Wine":
            yield from _prefixes_in(directory.parent, source, max_depth=1)
        else:
            yield from _prefixes_in(directory, source)


def detect_games(home: Optional[Path] = None) -> list[GameInstall]:
    """Return local Proton prefixes, plus conventional Heroic/Lutris prefixes."""
    home = (home or Path.home()).expanduser()
    unique: dict[str, GameInstall] = {}
    for game in (*_steam_games(home), *_other_prefixes(home)):
        unique.setdefault(str(game.prefix.resolve()), game)
    return sorted(unique.values(), key=lambda game: (game.name.casefold(), game.source))


def steam_prefixes(home: Optional[Path] = None, app_id: Optional[str] = None) -> list[Path]:
    """Find Proton prefixes across the default and additional Steam libraries."""
    home = (home or Path.home()).expanduser()
    prefixes: list[Path] = []
    for root in _steam_roots(home):
        for library in _steam_libraries(root):
            compatdata = library / "steamapps" / "compatdata"
            if not compatdata.is_dir():
                continue
            entries = [compatdata / app_id] if app_id else list(compatdata.iterdir())
            for entry in entries:
                prefix = entry / "pfx"
                if (prefix / "drive_c").is_dir():
                    prefixes.append(prefix.resolve())
    return list(dict.fromkeys(prefixes))
