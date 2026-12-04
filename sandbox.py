"""Disposable Steam game and Wine-prefix snapshots for translation installers."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Optional

from detectors import GameInstall

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class PrefixChange:
    root: str
    relative_path: str
    change: str


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _snapshot_entries(root: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        dirs[:] = [name for name in dirs if not (current_path / name).is_symlink()]
        for name in files:
            path = current_path / name
            if path.is_symlink() or not path.is_file():
                continue
            entries[path.relative_to(root).as_posix()] = _digest(path)
    return entries


def _overlay_whiteouts(root: Path) -> set[str]:
    removed: set[str] = set()
    for current, dirs, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in list(dirs) + files:
            path = current_path / name
            try:
                details = path.lstat()
            except OSError:
                continue
            is_whiteout = stat.S_ISCHR(details.st_mode) and details.st_rdev == 0
            if not is_whiteout:
                try:
                    is_whiteout = os.getxattr(path, "trusted.overlay.whiteout") == b"y"
                except (AttributeError, OSError):
                    pass
            if is_whiteout:
                removed.add(path.relative_to(root).as_posix())
    return removed


_EXCLUDED_NAMES = re.compile(
    r"^(?:unins(?:tall)?\d*|uninstall(?:er)?|install(?:ation)?\.log|setup\.log|"
    r"setup\.iss|install\.iss|uninstall\.log|unins\d*\.dat)$",
    re.IGNORECASE,
)
_EXCLUDED_SUFFIXES = {".exe", ".msi", ".msix", ".iss", ".reg", ".log", ".manifest"}
_BACKUP_DIRECTORY = "_backup_linux_traducoes"


def _is_distribution_file(relative: str) -> bool:
    path = PurePosixPath(relative)
    if _BACKUP_DIRECTORY.casefold() in {part.casefold() for part in path.parts}:
        return False
    if path.suffix.casefold() in _EXCLUDED_SUFFIXES or _EXCLUDED_NAMES.match(path.name):
        return False
    return True


class WinePrefixSandbox:
    """Run an installer in Bubblewrap with writable snapshots of prefix and game."""

    def __init__(self, game: GameInstall, temp_dir: Optional[Path] = None) -> None:
        self.game = game
        self.source_prefix = game.prefix.expanduser().resolve()
        if game.game_dir is None or not game.game_dir.is_dir():
            raise ValueError(
                "A pasta de instalação do jogo não foi encontrada na biblioteca Steam; "
                "não é seguro executar o instalador sem isolá-la."
            )
        self.source_game = game.game_dir.expanduser().resolve()
        self.source_compatdata = (game.compatdata or self.source_prefix.parent).expanduser().resolve()
        if self.source_prefix != self.source_compatdata / "pfx":
            raise ValueError("O prefixo Proton precisa ser pfx dentro do compatdata deste jogo.")
        if self.source_prefix == self.source_game or self.source_prefix in self.source_game.parents:
            raise ValueError("O prefixo Wine e a pasta do jogo não podem se sobrepor.")

        temporary_parent = Path(temp_dir).expanduser().resolve() if temp_dir else Path("/var/tmp")
        if temporary_parent == Path("/tmp") or Path("/tmp") in temporary_parent.parents:
            raise ValueError("O snapshot precisa ficar fora de /tmp para manter um /tmp privado.")
        self._temporary_directory = tempfile.TemporaryDirectory(
            prefix="traducao-steam-",
            dir=str(temporary_parent),
        )
        self.temp_root = Path(self._temporary_directory.name).resolve()
        self.working_compatdata = self.temp_root / "compatdata"
        self.working_prefix = self.working_compatdata / "pfx"
        self.empty_compatdata = self.temp_root / "empty-compatdata"
        self.upper_compatdata = self.temp_root / "upper-compatdata"
        self.work_compatdata = self.temp_root / "work-compatdata"
        self.upper_game = self.temp_root / "upper-game"
        self.work_game = self.temp_root / "work-game"
        self.proton_directory = (
            game.proton_runner.resolve().parent
            if game.proton_runner is not None and game.proton_runner.is_file()
            else None
        )
        self.upper_proton = self.temp_root / "upper-proton"
        self.work_proton = self.temp_root / "work-proton"
        self.temp_home = self.temp_root / "home"
        self.source_steam_config = Path.home() / ".steam"
        self.working_steam_config = self.temp_home / ".steam"
        self.x11_socket_directory = Path("/tmp/.X11-unix")
        self.staged_x11_socket_directory = self.temp_root / "x11-sockets"
        self.last_output = ""
        for directory in (
            self.temp_home,
            self.empty_compatdata,
            self.upper_compatdata,
            self.work_compatdata,
            self.upper_game,
            self.work_game,
            self.working_compatdata,
        ):
            directory.mkdir()
        if self.proton_directory is not None:
            self.upper_proton.mkdir()
            self.work_proton.mkdir()
        if self.source_steam_config.is_dir():
            self.working_steam_config.mkdir()
        if self.x11_socket_directory.is_dir():
            self.staged_x11_socket_directory.mkdir()
        self.compatdata_lower = (
            self.source_compatdata if self.source_compatdata.is_dir() else self.empty_compatdata
        )

    def run(self, executable: Path, arguments: Optional[list[str]] = None) -> int:
        executable = Path(executable).expanduser().resolve()
        if not executable.is_file():
            raise FileNotFoundError(f"Executável não encontrado: {executable}")
        installer_dir = self.temp_root / "installer"
        installer_dir.mkdir(exist_ok=True)
        working_executable = installer_dir / executable.name
        shutil.copy2(executable, working_executable)
        bubblewrap = shutil.which("bwrap")
        if not bubblewrap:
            raise FileNotFoundError(
                "Bubblewrap (bwrap) é necessário para executar o instalador sem alterar "
                "o jogo original. Instale o pacote bubblewrap."
            )
        wine = shutil.which("wine")
        proton = self.game.proton_runner
        if proton is not None and not proton.is_file():
            proton = None
        if proton is None and not wine:
            raise FileNotFoundError("Wine não encontrado no PATH.")

        environment = os.environ.copy()
        environment.update(
            {
                "HOME": str(self.temp_home),
                "TMPDIR": "/tmp",
                "WINEPREFIX": str(self.working_prefix),
                "STEAM_COMPAT_DATA_PATH": str(self.working_compatdata),
                "STEAM_COMPAT_APP_ID": self.game.app_id or "",
                "SteamAppId": self.game.app_id or "",
                "SteamGameId": self.game.app_id or "",
            }
        )
        if proton:
            environment["PROTON_LOG"] = "1"
        if self.game.steam_root:
            environment["STEAM_COMPAT_CLIENT_INSTALL_PATH"] = str(self.game.steam_root)

        sandbox_args = [
            bubblewrap,
            "--unshare-all",
            "--die-with-parent",
            "--ro-bind", "/", "/",
            "--dev", "/dev",
            "--proc", "/proc",
            "--bind", str(self.temp_root), str(self.temp_root),
        ]
        if self.source_steam_config.is_dir():
            sandbox_args.extend(
                [
                    "--ro-bind",
                    str(self.source_steam_config),
                    str(self.working_steam_config),
                ]
            )
        if self.x11_socket_directory.is_dir():
            sandbox_args.extend(
                [
                    "--ro-bind",
                    str(self.x11_socket_directory),
                    str(self.staged_x11_socket_directory),
                ]
            )
        sandbox_args.extend(
            [
                "--tmpfs", "/tmp",
                "--chmod", "1777", "/tmp",
            ]
        )
        if self.x11_socket_directory.is_dir():
            sandbox_args.extend(
                [
                    "--symlink",
                    str(self.staged_x11_socket_directory),
                    "/tmp/.X11-unix",
                ]
            )
        sandbox_args.extend(
            [
                "--overlay-src", str(self.compatdata_lower),
                "--overlay",
                str(self.upper_compatdata),
                str(self.work_compatdata),
                str(self.working_compatdata),
                "--overlay-src", str(self.source_game),
                "--overlay",
                str(self.upper_game),
                str(self.work_game),
                str(self.source_game),
            ]
        )
        if proton and self.proton_directory is not None:
            sandbox_args.extend(
                [
                    "--overlay-src",
                    str(self.proton_directory),
                    "--overlay",
                    str(self.upper_proton),
                    str(self.work_proton),
                    str(self.proton_directory),
                ]
            )
        if proton:
            run_command = [str(proton), "run", str(working_executable), *(arguments or [])]
        else:
            run_command = [str(wine), str(working_executable), *(arguments or [])]
        result = subprocess.run(
            [*sandbox_args, "--", *run_command],
            env=environment,
            text=True,
            capture_output=True,
            check=False,
        )
        self.last_output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
        LOGGER.info("Comando do instalador: %s", run_command)
        LOGGER.info("Código de saída do instalador: %s", result.returncode)
        if result.stdout:
            LOGGER.info("Saída padrão do instalador:\n%s", result.stdout)
        if result.stderr:
            LOGGER.warning("Saída de erro do instalador:\n%s", result.stderr)
        if proton and self.game.app_id:
            proton_log = self.temp_home / f"steam-{self.game.app_id}.log"
            if proton_log.is_file():
                try:
                    log_text = proton_log.read_text(encoding="utf-8", errors="replace")
                except OSError as error:
                    log_text = f"Não foi possível ler o log do Proton: {error}"
                LOGGER.info("Log do Proton (%s):\n%s", proton_log, log_text[-10000:])
                self.last_output = "\n".join(
                    part for part in (self.last_output, log_text[-10000:]) if part
                )
        return result.returncode

    def changes(self) -> list[PrefixChange]:
        """Return changed game files from the OverlayFS upper layer."""
        changes: list[PrefixChange] = []
        for relative in sorted(_snapshot_entries(self.upper_game)):
            if not _is_distribution_file(relative):
                continue
            original = self.source_game / Path(*PurePosixPath(relative).parts)
            kind = "modified" if original.is_file() else "added"
            changes.append(PrefixChange("game", relative, kind))
        for relative in sorted(_overlay_whiteouts(self.upper_game)):
            if _is_distribution_file(relative):
                changes.append(PrefixChange("game", relative, "removed"))
        changes.sort(key=lambda change: change.relative_path)
        return changes

    def payload_path(self, change: PrefixChange) -> Path:
        if change.root != "game":
            raise ValueError(f"Raiz de alteração inválida: {change.root}")
        relative = _safe_relative_path(change.relative_path)
        source = self.upper_game / relative
        if not source.is_file() or source.is_symlink():
            raise FileNotFoundError(f"Arquivo do snapshot não encontrado: {source}")
        return source

    def close(self) -> None:
        self._temporary_directory.cleanup()

    def __enter__(self) -> "WinePrefixSandbox":
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        self.close()


def _safe_relative_path(value: str) -> Path:
    relative = PurePosixPath(value)
    windows_path = PureWindowsPath(value)
    if (
        relative.is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
        or "\\" in value
        or not relative.parts
        or any(part in {"..", ""} for part in relative.parts)
    ):
        raise ValueError(f"Caminho relativo inválido: {value}")
    return Path(*relative.parts)
