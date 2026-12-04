"""Build a delta-only AppImage installer for a Steam/Proton game translation."""

from __future__ import annotations

import binascii
import json
import os
import re
import shutil
import struct
import subprocess
import zlib
from pathlib import Path
from typing import Optional

from detectors import GameInstall
from sandbox import PrefixChange, WinePrefixSandbox


APP_RUN = r'''#!/bin/sh
set -eu
APPDIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
exec python3 "$APPDIR/usr/share/traducao-appimage/manager.py" "$@"
'''


MANAGER = r'''from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

APPDIR = Path(__file__).resolve().parents[3]
DATA = APPDIR / "usr" / "share" / "traducao-appimage"
MANIFEST = json.loads((DATA / "manifest.json").read_text(encoding="utf-8"))
BACKUP_NAME = "_backup_linux_traducoes"


def safe_relative(value):
    posix = PurePosixPath(value)
    win = PureWindowsPath(value)
    if (posix.is_absolute() or win.is_absolute() or win.drive or "\\" in value
            or not posix.parts or any(part in {"", ".", ".."} for part in posix.parts)):
        raise ValueError("Caminho inseguro no manifesto: " + value)
    if posix.parts[0].casefold() == BACKUP_NAME.casefold():
        raise ValueError("O manifesto tenta acessar a pasta de backup.")
    return Path(*posix.parts)


def safe_target(root, relative):
    path = root
    for part in relative.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("O caminho de destino contém link simbólico: " + str(path))
    return path


def steam_roots():
    home = Path.home()
    candidates = [
        home / ".steam" / "steam",
        home / ".steam" / "root",
        home / ".local" / "share" / "Steam",
        home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam",
    ]
    result = []
    for path in candidates:
        if path.is_dir() and path.resolve() not in result:
            result.append(path.resolve())
    return result


def libraries(root):
    result = [root]
    config = root / "steamapps" / "libraryfolders.vdf"
    if config.is_file():
        text = config.read_text(encoding="utf-8", errors="replace")
        for value in re.findall(r'"path"\s+"([^"]+)"', text):
            path = Path(value.replace("\\\\", "\\"))
            if path.is_dir():
                result.append(path)
    unique = {}
    for path in result:
        unique.setdefault(str(path.resolve()), path.resolve())
    return list(unique.values())


def find_targets():
    app_id = str(MANIFEST["app_id"])
    install_dir = safe_relative(MANIFEST["install_dir"])
    targets = []
    for root in steam_roots():
        for library in libraries(root):
            prefix = library / "steamapps" / "compatdata" / app_id / "pfx"
            game = library / "steamapps" / "common" / install_dir
            if game.is_dir():
                targets.append((library, prefix.resolve(), game.resolve()))
    return targets


def choose_action():
    choices = [("install", "Instalar / reinstalar"), ("restore", "Restaurar / remover")]
    if shutil.which("zenity"):
        command = ["zenity", "--list", "--radiolist", "--title=Instalador de tradução",
                   "--column=", "--column=Ação", "TRUE", choices[0][1],
                   "FALSE", choices[1][1], "--print-column=2"]
        result = subprocess.run(command, text=True, capture_output=True, check=False)
        if result.returncode:
            return None
        return "install" if result.stdout.strip() == choices[0][1] else "restore"
    if shutil.which("kdialog"):
        result = subprocess.run(["kdialog", "--menu", "Escolha uma ação",
                                 "1", choices[0][1], "2", choices[1][1]],
                                text=True, capture_output=True, check=False)
        if result.returncode:
            return None
        return "install" if result.stdout.strip() == "1" else "restore"
    print("1) Instalar / reinstalar")
    print("2) Restaurar / remover")
    answer = input("Escolha (1/2): ").strip()
    return {"1": "install", "2": "restore"}.get(answer)


def choose_target(targets):
    if len(targets) == 1:
        return targets[0]
    labels = [f"{game} — {library}" for library, _prefix, game in targets]
    if shutil.which("zenity"):
        result = subprocess.run(["zenity", "--list", "--title=Selecione a instalação Steam",
                                 "--column=Jogo / biblioteca", *labels],
                                text=True, capture_output=True, check=False)
        if result.returncode:
            return None
        selected = result.stdout.strip()
    elif shutil.which("kdialog"):
        items = []
        for index, label in enumerate(labels):
            items.extend([str(index), label])
        result = subprocess.run(["kdialog", "--menu", "Selecione a instalação Steam", *items],
                                text=True, capture_output=True, check=False)
        if result.returncode:
            return None
        try:
            return targets[int(result.stdout.strip())]
        except (ValueError, IndexError):
            return None
    else:
        for index, label in enumerate(labels, 1):
            print(f"{index}) {label}")
        try:
            selected_index = int(input("Escolha a instalação: ").strip()) - 1
            return targets[selected_index] if 0 <= selected_index < len(targets) else None
        except ValueError:
            return None
    try:
        return targets[labels.index(selected)]
    except ValueError:
        return None


def state_paths(game_dir):
    backup_root = game_dir / BACKUP_NAME
    if backup_root.is_symlink():
        raise ValueError("A pasta de backup não pode ser um link simbólico.")
    folder_name = (re.sub(r"[^A-Za-z0-9._-]+", "-", MANIFEST["name"]).strip("-")
                   or "traducao") + "-" + str(MANIFEST["app_id"])
    folder = backup_root / folder_name
    if folder.is_symlink():
        raise ValueError("A pasta da tradução não pode ser um link simbólico.")
    return folder, folder / "state.json", folder / "files"


def load_state(state_file):
    if state_file.is_symlink():
        raise ValueError("O arquivo de backup não pode ser um link simbólico.")
    if not state_file.is_file():
        return {"active": False, "files": {}}
    state = json.loads(state_file.read_text(encoding="utf-8"))
    if not isinstance(state.get("files"), dict):
        raise ValueError("Arquivo de backup inválido.")
    return state


def save_state(state_file, state):
    state_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = state_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, state_file)


def restore_files(prefix, game, state, files_dir):
    roots = {"prefix": prefix, "game": game}
    for key, entry in state["files"].items():
        root_name, value = key.split(":", 1)
        if root_name not in roots:
            raise ValueError("Raiz inválida no backup: " + root_name)
        relative = safe_relative(value)
        target = safe_target(roots[root_name], relative)
        if entry["existed"]:
            backup = safe_target(files_dir, Path(root_name) / relative)
            if not backup.is_file():
                raise FileNotFoundError("Backup não encontrado: " + str(backup))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, target)
        elif target.is_file():
            target.unlink()
    state["active"] = False


def install(prefix, game, state, state_file, files_dir):
    if state["active"]:
        restore_files(prefix, game, state, files_dir)

    roots = {"prefix": prefix, "game": game}
    files_dir.mkdir(parents=True, exist_ok=True)
    for item in MANIFEST["changes"]:
        root_name = item["root"]
        if root_name not in roots or item["change"] not in {"added", "modified", "removed"}:
            raise ValueError("Alteração inválida no manifesto.")
        relative = safe_relative(item["path"])
        target = safe_target(roots[root_name], relative)
        key = root_name + ":" + relative.as_posix()
        if key not in state["files"]:
            existed = target.is_file()
            state["files"][key] = {"existed": existed}
            if existed:
                backup = safe_target(files_dir, Path(root_name) / relative)
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, backup)
            save_state(state_file, state)
        if item["change"] == "removed":
            if target.is_file():
                target.unlink()
        else:
            source = safe_target(DATA / "payload", Path(root_name) / relative)
            if not source.is_file():
                raise FileNotFoundError("Arquivo do pacote ausente: " + str(source))
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + ".traducao-tmp")
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
    state["active"] = True
    save_state(state_file, state)


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else choose_action()
    if action not in {"install", "restore"}:
        return 0
    targets = find_targets()
    if not targets:
        raise RuntimeError("Não encontrei o jogo e o prefixo Proton. Verifique a instalação Steam e o AppID.")
    selected = choose_target(targets)
    if selected is None:
        return 0
    _library, prefix, game = selected
    backup_dir, state_file, files_dir = state_paths(game)
    state = load_state(state_file)
    if action == "install":
        install(prefix, game, state, state_file, files_dir)
        print("Tradução instalada. Backup original: " + str(backup_dir))
    else:
        if not state["files"]:
            raise RuntimeError("Não há backup desta tradução para restaurar.")
        restore_files(prefix, game, state, files_dir)
        save_state(state_file, state)
        print("Arquivos originais restaurados. Backup mantido em: " + str(backup_dir))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("Erro: " + str(error), file=sys.stderr)
        raise SystemExit(1)
'''


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-")
    return cleaned or "Traducao"


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", binascii.crc32(body) & 0xFFFFFFFF)


def _default_icon_png() -> bytes:
    width = height = 128
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            if 8 <= x < 120 and 8 <= y < 120:
                color = (67, 85, 165, 255)
                if 34 <= x < 94 and (36 <= y < 46 or 58 <= y < 68 or 80 <= y < 90):
                    color = (255, 255, 255, 255)
                elif 34 <= x < 45 and 36 <= y < 90:
                    color = (255, 255, 255, 255)
            else:
                color = (0, 0, 0, 0)
            row.extend(color)
        rows.append(bytes(row))
    pixels = zlib.compress(b"".join(rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">2I5B", width, height, 8, 6, 0, 0, 0))
        + _png_chunk(b"IDAT", pixels)
        + _png_chunk(b"IEND", b"")
    )


def create_appdir(
    sandbox: WinePrefixSandbox,
    appdir: Path,
    game: GameInstall,
    name: Optional[str] = None,
) -> Path:
    """Create an AppDir with only changed game/prefix files, not a full Wine prefix."""
    appdir = Path(appdir).expanduser().resolve()
    if appdir.exists():
        raise FileExistsError(f"O AppDir já existe: {appdir}")
    if not game.app_id or not game.game_dir:
        raise ValueError("A criação do AppImage exige AppID e pasta do jogo detectados pela Steam.")
    install_dir = game.game_dir.name
    app_name = name or game.name
    safe_name = _safe_name(app_name)
    data_dir = appdir / "usr" / "share" / "traducao-appimage"
    payload_dir = data_dir / "payload"
    payload_dir.mkdir(parents=True, exist_ok=True)

    changes = sandbox.changes()
    if not changes:
        raise ValueError("Nenhum arquivo de tradução foi detectado no snapshot.")
    manifest_changes = []
    for change in changes:
        manifest_changes.append(
            {"root": change.root, "path": change.relative_path, "change": change.change}
        )
        if change.change != "removed":
            destination = payload_dir / change.root / Path(*Path(change.relative_path).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(sandbox.payload_path(change), destination)

    manifest = {
        "name": app_name,
        "app_id": game.app_id,
        "install_dir": install_dir,
        "changes": manifest_changes,
    }
    (data_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    compile(MANAGER, "manager.py", "exec")
    manager_path = data_dir / "manager.py"
    manager_path.write_text(MANAGER, encoding="utf-8")
    (appdir / "AppRun").write_text(APP_RUN, encoding="utf-8")
    (appdir / "AppRun").chmod(0o755)
    if game.icon and game.icon.is_file() and game.icon.suffix.lower() == ".png":
        shutil.copy2(game.icon, appdir / "appimage.png")
    elif game.icon and game.icon.is_file() and game.icon.suffix.lower() in {".jpg", ".jpeg"}:
        try:
            import gi

            gi.require_version("GdkPixbuf", "2.0")
            from gi.repository import GdkPixbuf
        except (ImportError, ValueError) as error:
            raise RuntimeError(f"Não foi possível converter o ícone Steam para PNG: {error}") from error
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(game.icon))
        if not pixbuf.savev(str(appdir / "appimage.png"), "png", [], []):
            raise RuntimeError(f"Falha ao converter o ícone Steam: {game.icon}")
    else:
        (appdir / "appimage.png").write_bytes(_default_icon_png())

    desktop_name = app_name.replace("\n", " ").replace("\r", " ")
    desktop = (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={desktop_name}\n"
        "Comment=Instala, reinstala ou restaura a tradução Steam/Proton\n"
        "Exec=AppRun\n"
        "Icon=appimage\n"
        "Categories=Game;Utility;\n"
        "Terminal=true\n"
    )
    (appdir / f"{safe_name}.desktop").write_text(desktop, encoding="utf-8")
    return appdir


def build_appimage(
    sandbox: WinePrefixSandbox,
    output: Path,
    game: GameInstall,
    name: Optional[str] = None,
    appimagetool: Optional[str] = None,
) -> Path:
    """Build the translation AppImage using appimagetool."""
    output = Path(output).expanduser().resolve()
    if output.exists():
        raise FileExistsError(f"O arquivo de saída já existe: {output}")
    tool = appimagetool or os.environ.get("APPIMAGETOOL") or shutil.which("appimagetool")
    if not tool:
        raise FileNotFoundError("appimagetool não encontrado; instale-o ou defina APPIMAGETOOL.")
    output.parent.mkdir(parents=True, exist_ok=True)
    appdir = output.parent / f"{_safe_name(name or game.name)}.AppDir"
    create_appdir(sandbox, appdir, game, name)
    subprocess.run([tool, str(appdir), str(output)], check=True)
    return output
