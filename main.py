"""GTK 3 tool to build Steam/Proton translation installer AppImages."""

from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler
import subprocess
import sys
import threading
from pathlib import Path
from types import TracebackType
from typing import Optional

LOG_DIRECTORY = Path(__file__).resolve().parent / "logs"
LOG_FILE = LOG_DIRECTORY / "execucoes.log"
LOGGER = logging.getLogger(__name__)


def _configure_logging() -> None:
    LOG_DIRECTORY.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        handlers=[
            RotatingFileHandler(
                LOG_FILE,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            ),
            logging.StreamHandler(sys.stderr),
        ],
        force=True,
    )
    LOGGER.info("Iniciando execução; log em %s", LOG_FILE)


def _log_uncaught_exception(
    exception_type: type[BaseException],
    exception: BaseException,
    traceback: Optional[TracebackType],
) -> None:
    if issubclass(exception_type, KeyboardInterrupt):
        sys.__excepthook__(exception_type, exception, traceback)
        return
    LOGGER.critical(
        "Exceção não tratada",
        exc_info=(exception_type, exception, traceback),
    )


def _log_uncaught_thread_exception(arguments: threading.ExceptHookArgs) -> None:
    LOGGER.critical(
        "Exceção não tratada na thread %s",
        arguments.thread.name if arguments.thread else "(desconhecida)",
        exc_info=(
            arguments.exc_type,
            arguments.exc_value,
            arguments.exc_traceback,
        ),
    )


from appimage_builder import build_appimage
from detectors import GameInstall, detect_games
from sandbox import WinePrefixSandbox


def _run_cli(arguments: argparse.Namespace) -> int:
    for game in detect_games():
        game_dir = str(game.game_dir) if game.game_dir else "-"
        print(f"{game.name}\t{game.app_id or '-'}\t{game.source}\t{game.prefix}\t{game_dir}")
    return 0


def _run_gui() -> int:
    try:
        import gi

        gi.require_version("Gdk", "3.0")
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gdk, GLib, Gtk, Pango
    except (ImportError, ValueError) as error:
        LOGGER.exception("Não foi possível iniciar GTK 3 / PyGObject")
        print(f"GTK 3 / PyGObject não está disponível: {error}", file=sys.stderr)
        return 1

    class MainWindow(Gtk.Window):
        def __init__(self) -> None:
            super().__init__(title="Criador de AppImage de Tradução Steam")
            self.set_border_width(12)
            display = Gdk.Display.get_default()
            monitor = display.get_monitor(0) if display and display.get_n_monitors() else None
            workarea = monitor.get_workarea() if monitor else None
            width = min(900, max(320, workarea.width - 48)) if workarea else 900
            height = min(500, max(300, workarea.height - 80)) if workarea else 500
            self.window_size = (width, height)
            self.set_default_size(*self.window_size)
            self.games: list[GameInstall] = []
            self.sandbox: Optional[WinePrefixSandbox] = None
            self.sandbox_game: Optional[GameInstall] = None
            self.installer_thread: Optional[threading.Thread] = None
            self.closing = False
            self.busy = False

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.add(outer)
            intro = Gtk.Label(
                label=(
                    "Selecione um jogo Steam/Proton. O instalador será executado em um "
                    "snapshot isolado; o jogo original só muda quando você executar o AppImage."
                )
            )
            intro.set_line_wrap(True)
            intro.set_xalign(0)
            outer.pack_start(intro, False, False, 0)

            self.store = Gtk.ListStore(str, str, str, str, str, str)
            self.tree = Gtk.TreeView(model=self.store)
            column_widths = (140, 70, 160, 210, 210)
            for index, (title, width) in enumerate(
                zip(
                    ("Jogo", "AppID", "Origem", "Pasta Steam", "Prefixo Proton"),
                    column_widths,
                )
            ):
                renderer = Gtk.CellRendererText()
                renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
                column = Gtk.TreeViewColumn(title, renderer, text=index)
                column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
                column.set_fixed_width(width)
                column.set_resizable(True)
                self.tree.append_column(column)
            self.tree.get_selection().set_mode(Gtk.SelectionMode.SINGLE)
            tree_scroll = Gtk.ScrolledWindow()
            tree_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            tree_scroll.add(self.tree)
            outer.pack_start(tree_scroll, True, True, 0)

            buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            outer.pack_start(buttons, False, False, 0)
            refresh = Gtk.Button(label="Atualizar jogos")
            refresh.connect("clicked", lambda _button: self.refresh())
            buttons.pack_start(refresh, False, False, 0)
            self.run_button = Gtk.Button(label="Escolher .exe e analisar")
            self.run_button.connect("clicked", self.run_installer)
            buttons.pack_start(self.run_button, False, False, 0)
            self.build_button = Gtk.Button(label="Criar AppImage")
            self.build_button.connect("clicked", self.build)
            buttons.pack_end(self.build_button, False, False, 0)

            self.status = Gtk.Label(
                label="Requer Proton ou Wine, Bubblewrap (bwrap), appimagetool e Python 3 no Linux."
            )
            self.status.set_xalign(0)
            self.status.set_line_wrap(True)
            outer.pack_start(self.status, False, False, 0)
            self.connect("destroy", self.on_destroy)
            self.refresh()

        def refresh(self) -> None:
            self.games = detect_games()
            self.store.clear()
            for game in self.games:
                prefix_state = (
                    str(game.prefix)
                    if (game.prefix / "drive_c").is_dir()
                    else f"{game.prefix} (será inicializado no snapshot)"
                )
                self.store.append(
                    [
                        game.name,
                        game.app_id or "—",
                        game.source,
                        str(game.game_dir) if game.game_dir else "Pasta não encontrada",
                        prefix_state,
                        str(game.prefix),
                    ]
                )
            self.status.set_text(
                f"{len(self.games)} jogo(s)/prefixo(s) encontrado(s). "
                if self.games
                else (
                    "Nenhum jogo Steam encontrado. O Fedora procura manifestos em "
                    "~/.steam e nas bibliotecas Linux; a Steam instalada no Windows não "
                    "cria prefixos Proton acessíveis aqui."
                )
            )

        def selected_game(self) -> Optional[GameInstall]:
            _model, row = self.tree.get_selection().get_selected()
            if row is None:
                return None
            selected_prefix = Path(_model[row][5])
            return next((game for game in self.games if game.prefix == selected_prefix), None)

        def choose_file(self, title: str, save: bool = False) -> Optional[Path]:
            action = Gtk.FileChooserAction.SAVE if save else Gtk.FileChooserAction.OPEN
            button = Gtk.STOCK_SAVE if save else Gtk.STOCK_OPEN
            dialog = Gtk.FileChooserDialog(
                title=title,
                parent=self,
                action=action,
            )
            size_limit = Gdk.Geometry()
            size_limit.max_width, size_limit.max_height = self.window_size
            dialog.set_geometry_hints(dialog, size_limit, Gdk.WindowHints.MAX_SIZE)
            dialog.set_default_size(*self.window_size)
            dialog.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
            dialog.set_modal(True)
            dialog.add_buttons(
                Gtk.STOCK_CANCEL,
                Gtk.ResponseType.CANCEL,
                button,
                Gtk.ResponseType.ACCEPT,
            )
            if save:
                dialog.set_current_name("traducao.AppImage")
            else:
                file_filter = Gtk.FileFilter()
                file_filter.set_name("Instaladores Windows (*.exe)")
                file_filter.add_pattern("*.exe")
                file_filter.add_pattern("*.EXE")
                dialog.add_filter(file_filter)
            response = dialog.run()
            filename = dialog.get_filename() if response == Gtk.ResponseType.ACCEPT else None
            dialog.destroy()
            return Path(filename) if filename else None

        def show_error(self, message: str) -> None:
            if len(message) > 1000:
                message = f"{message[:1000]}…\n\nDetalhes completos: {LOG_FILE}"
            dialog = Gtk.MessageDialog(
                transient_for=self,
                modal=True,
                message_type=Gtk.MessageType.ERROR,
                buttons=Gtk.ButtonsType.CLOSE,
                text="Não foi possível concluir a operação",
            )
            dialog.format_secondary_text(message)
            dialog.run()
            dialog.destroy()

        def show_warning(self, message: str) -> None:
            if len(message) > 1000:
                message = f"{message[:1000]}…\n\nDetalhes completos: {LOG_FILE}"
            dialog = Gtk.MessageDialog(
                transient_for=self,
                modal=True,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.CLOSE,
                text="Verifique o resultado do instalador",
            )
            dialog.format_secondary_text(message)
            dialog.run()
            dialog.destroy()

        def set_busy(self, busy: bool) -> None:
            self.busy = busy
            self.run_button.set_sensitive(not busy)
            self.build_button.set_sensitive(not busy)

        def run_installer(self, _button: Gtk.Button) -> None:
            if self.busy:
                return
            game = self.selected_game()
            if game is None:
                self.status.set_text("Selecione um jogo primeiro.")
                return
            if game.source.startswith("Steam") and (not game.app_id or not game.game_dir):
                self.show_error("O AppID ou a pasta do jogo não foi encontrado no manifesto Steam.")
                return
            installer = self.choose_file("Selecione o instalador de tradução")
            if installer is None:
                return

            if self.sandbox is not None:
                self.sandbox.close()
                self.sandbox = None
                self.sandbox_game = None
            self.set_busy(True)
            self.status.set_text(
                "Preparando snapshots OverlayFS isolados do prefixo Proton e do jogo..."
            )

            def worker() -> None:
                sandbox: Optional[WinePrefixSandbox] = None
                try:
                    sandbox = WinePrefixSandbox(game)
                    return_code = sandbox.run(installer)
                    changes = sandbox.changes()
                    GLib.idle_add(
                        self.finish_installer,
                        sandbox,
                        return_code,
                        len(changes),
                        None,
                        sandbox.last_output,
                    )
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    LOGGER.exception("Falha ao executar o instalador no snapshot")
                    if sandbox is not None:
                        sandbox.close()
                    GLib.idle_add(self.finish_installer, None, -1, 0, str(error), "")

            self.installer_thread = threading.Thread(target=worker, daemon=True)
            self.installer_thread.start()

        def finish_installer(
            self,
            sandbox: Optional[WinePrefixSandbox],
            return_code: int,
            changed_files: int,
            error: Optional[str],
            detail: str,
        ) -> bool:
            if self.closing:
                if sandbox is not None:
                    sandbox.close()
                return False
            self.set_busy(False)
            if error is not None:
                self.show_error(error)
                self.status.set_text("Não foi possível executar o instalador isolado.")
            else:
                LOGGER.info(
                    "Snapshot concluído: código de saída=%s; arquivos elegíveis alterados=%s",
                    return_code,
                    changed_files,
                )
                self.sandbox = sandbox
                self.sandbox_game = sandbox.game if sandbox is not None else None
                if return_code and changed_files:
                    LOGGER.error(
                        "Instalador retornou %s; arquivos elegíveis alterados: %s\n%s",
                        return_code,
                        changed_files,
                        detail,
                    )
                    self.show_warning(
                        f"O instalador retornou código {return_code}, mas foram detectados "
                        f"{changed_files} arquivo(s) modificados. Confira se a tradução foi "
                        f"instalada corretamente antes de criar o AppImage.\n\nLog detalhado: {LOG_FILE}"
                    )
                elif return_code:
                    LOGGER.error(
                        "Instalador retornou %s sem alterações elegíveis\n%s",
                        return_code,
                        detail,
                    )
                    self.show_error(
                        f"O instalador terminou com código {return_code} e nenhum arquivo "
                        f"elegível foi alterado.\n\nLog detalhado: {LOG_FILE}"
                    )
                self.status.set_text(
                    f"Execução finalizada (código {return_code}); "
                    f"{changed_files} arquivo(s) modificados elegíveis para o pacote."
                )
            return False

        def build(self, _button: Gtk.Button) -> None:
            if self.busy:
                return
            game = self.selected_game()
            if game is None or self.sandbox is None or self.sandbox_game is None:
                self.status.set_text("Selecione um jogo e execute primeiro o instalador no snapshot.")
                return
            if game.prefix != self.sandbox_game.prefix:
                self.status.set_text("O snapshot pertence a outro jogo. Execute novamente o instalador selecionado.")
                return
            output = self.choose_file("Salvar AppImage", save=True)
            if output is None:
                return
            self.set_busy(True)
            self.status.set_text("Montando AppImage apenas com as alterações da tradução...")

            def worker() -> None:
                try:
                    result = build_appimage(self.sandbox, output, game)
                    GLib.idle_add(self.finish_build, str(result), None)
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    LOGGER.exception("Falha ao gerar o AppImage")
                    GLib.idle_add(self.finish_build, None, str(error))

            self.installer_thread = threading.Thread(target=worker, daemon=True)
            self.installer_thread.start()

        def finish_build(self, result: Optional[str], error: Optional[str]) -> bool:
            if self.closing:
                if self.sandbox is not None:
                    self.sandbox.close()
                return False
            self.set_busy(False)
            if error is not None:
                self.show_error(error)
                self.status.set_text("A geração do AppImage falhou.")
            else:
                self.status.set_text(f"AppImage criado: {result}")
            return False

        def on_destroy(self, _window: Gtk.Window) -> None:
            self.closing = True
            if self.sandbox is not None and not self.busy:
                self.sandbox.close()

    window = MainWindow()
    window.show_all()
    Gtk.main()
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    _configure_logging()
    sys.excepthook = _log_uncaught_exception
    threading.excepthook = _log_uncaught_thread_exception
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="listar prefixos e jogos detectados")
    arguments = parser.parse_args(argv)
    if arguments.list:
        return _run_cli(arguments)
    return _run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
