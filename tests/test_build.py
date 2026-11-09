"""Compiling: how the build is assembled, and how the program finds its files and starts its pieces when compiled."""

from __future__ import annotations

import importlib
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from chatly import components, launcher
from common import config, paths, procs
from scripts import build


# ---- the build recipe ----------------------------------------------------------------------------


def test_the_recipe_points_at_files_that_exist():
    assert build.ENTRY.exists()
    for source, _ in build.DATA:
        assert (build.ROOT / source).exists(), source
    for name in build.SIDE_FILES:
        assert (build.ROOT / name).exists(), name


def spec_namespace(monkeypatch, tmp_path):
    """Run the generated spec with stand-ins for PyInstaller's classes and report how they were called."""
    monkeypatch.setattr(build, "SPEC", tmp_path / "chatly.spec")
    calls = {}

    def recorder(kind):
        def make(*args, **kwargs):
            calls.setdefault(kind, []).append((args, kwargs))
            return f"<{kind}>"
        return make

    class Analysis:
        def __init__(self, *args, **kwargs):
            calls["Analysis"] = (args, kwargs)
            self.pure = self.scripts = self.binaries = self.datas = []

    namespace = {"Analysis": Analysis, "PYZ": recorder("PYZ"), "EXE": recorder("EXE"), "COLLECT": recorder("COLLECT")}
    import PyInstaller.utils.hooks as hooks

    monkeypatch.setattr(hooks, "collect_submodules", lambda package: [f"{package}.submodule"])
    exec(build.spec_text(), namespace)
    return calls


def test_the_build_makes_a_folder_with_two_executables_one_without_a_console(monkeypatch, tmp_path):
    calls = spec_namespace(monkeypatch, tmp_path)
    executables = {kwargs["name"]: kwargs["console"] for _, kwargs in calls["EXE"]}
    assert executables == {"chatly": False, "chatly-console": True}  # the one people open has no console window
    assert all(kwargs["exclude_binaries"] for _, kwargs in calls["EXE"])  # libraries are shared, in one folder
    (collect_args, collect_kwargs), = calls["COLLECT"]
    assert collect_kwargs["name"] == "chatly" and len(collect_args) >= 3  # both executables go into one folder
    assert not hasattr(build, "build_exe")  # a lone .exe has no config, certificates or .env, and unpacks per process


def test_the_recipe_bundles_the_web_page_and_the_dynamically_imported_servers(monkeypatch, tmp_path):
    calls = spec_namespace(monkeypatch, tmp_path)
    (_, analysis), = [calls["Analysis"]]
    assert {target for _, target in analysis["datas"]} == {"web/static", "gui_common/icons"}
    assert {"uvicorn.submodule", "websockets.submodule"} <= set(analysis["hiddenimports"])
    assert {"pytest", "playwright"} <= set(analysis["excludes"])  # test-only tools stay out of the program
    assert analysis["pathex"] == [str(build.ROOT)]


def test_the_command_builds_from_the_spec_file(monkeypatch, tmp_path):
    monkeypatch.setattr(build, "SPEC", tmp_path / "work" / "chatly.spec")
    command = build.pyinstaller_command()
    assert command[-1] == str(build.SPEC) and build.SPEC.exists()
    assert "--noconfirm" in command and "--clean" in command and "--onefile" not in command
    assert "PyInstaller" in command


def test_asking_for_the_old_exe_target_explains_and_builds_the_zip(monkeypatch, capsys):
    built = []
    monkeypatch.setattr(build, "ensure_pyinstaller", lambda: None)
    monkeypatch.setattr(build, "build_zip", lambda smoke: built.append(smoke))
    assert build.main(["exe"]) == 0 and built == [True]
    assert "não existe mais" in capsys.readouterr().err
    assert build.main(["--no-smoke"]) == 0 and built == [True, False]  # no argument: the zip


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    root = tmp_path / "project"
    (root / "certs").mkdir(parents=True)
    (root / "config.toml").write_text("[server]\n", encoding="utf-8")
    (root / ".env.example").write_text("LLM_API_KEY=\n", encoding="utf-8")
    for name in (*build.CERT_FILES, "gen_certs.sh"):
        (root / "certs" / name).write_text(name, encoding="utf-8")
    monkeypatch.setattr(build, "ROOT", root)
    return root


def test_the_side_files_go_beside_the_executable(fake_root, tmp_path):
    target = tmp_path / "out"
    target.mkdir()
    written = build.add_side_files(target, with_certs=True)
    assert {str(p).replace("\\", "/") for p in written} == {
        "config.toml", ".env.example", "LEIA-ME.txt", "certs/ca.pem", "certs/server.pem", "certs/server.key",
        "certs/gen_certs.sh",
    }
    assert all((target / p).exists() for p in written)
    readme = (target / "LEIA-ME.txt").read_text(encoding="utf-8")
    assert "chatly.exe --web" in readme and "Conectar novo usuário" in readme and "LLM_API_KEY" in readme


def test_without_certificates_nothing_secret_is_copied(fake_root, tmp_path):
    target = tmp_path / "out"
    target.mkdir()
    build.add_side_files(target, with_certs=False)
    assert not (target / "certs").exists()


def test_certificates_that_exist_are_not_regenerated(fake_root, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not run bash"))
    assert build.ensure_certs() is True


def test_the_zip_extracts_to_one_folder_with_the_program_inside(tmp_path):
    folder = tmp_path / "chatly"
    (folder / "_internal" / "lib").mkdir(parents=True)
    (folder / "chatly.exe").write_bytes(b"MZ")
    (folder / "_internal" / "lib" / "a.dll").write_bytes(b"dll")
    (folder / "config.toml").write_text("x", encoding="utf-8")
    archive = build.make_zip(folder, tmp_path / "chatly-windows.zip")
    with zipfile.ZipFile(archive) as z:
        assert sorted(z.namelist()) == ["chatly/_internal/lib/a.dll", "chatly/chatly.exe", "chatly/config.toml"]
        assert z.testzip() is None
    build.make_zip(folder, archive)  # building again replaces it
    assert zipfile.is_zipfile(archive)


# ---- running from a compiled build ---------------------------------------------------------------


def test_from_source_a_component_is_python_dash_m():
    assert procs.module_command("client.main", "--name", "a") == [sys.executable, "-m", "client.main", "--name", "a"]
    assert procs.module_command("web", python="py") == ["py", "-m", "web"]


def test_compiled_every_component_is_a_subcommand_of_the_same_executable(monkeypatch):
    monkeypatch.setattr(procs, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", r"C:\apps\chatly.exe")
    assert procs.module_command("server.main", "--no-tls") == [r"C:\apps\chatly.exe", "server", "--no-tls"]
    assert procs.module_command("client.main", "--host", "h")[:2] == [r"C:\apps\chatly.exe", "client"]
    assert procs.module_command("bot.main")[1] == "bot" and procs.module_command("web")[1] == "web"
    assert procs.module_command("web", python="py") == ["py", "-m", "web"]  # an explicit python still means -m
    assert set(procs.SUBCOMMANDS.values()) == set(components.COMPONENTS)


def test_the_launcher_builds_compiled_commands_too(monkeypatch):
    monkeypatch.setattr(procs, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", r"C:\apps\chatly.exe")
    parser = launcher.argparse.ArgumentParser()
    launcher.add_args(parser)
    commands = launcher.build_commands(parser.parse_args(["--web", "--users", "ana", "--no-tls"]))
    assert commands["servidor"] == [r"C:\apps\chatly.exe", "server", "--no-tls"]
    assert commands["bot"][:2] == [r"C:\apps\chatly.exe", "bot"]
    assert commands["web"][:2] == [r"C:\apps\chatly.exe", "web"]
    assert commands["ana"][:2] == [r"C:\apps\chatly.exe", "client"] and "--auto-connect" in commands["ana"]


def test_the_app_folder_is_the_project_from_source_and_the_executable_folder_when_compiled(monkeypatch):
    assert paths.app_dir() == Path(__file__).resolve().parent.parent
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(Path("C:/apps/chatly/chatly.exe")))
    assert paths.app_dir() == Path("C:/apps/chatly").resolve()


@pytest.mark.parametrize("name, module", [("server", "server.main"), ("client", "client.main"), ("bot", "bot.main"), ("web", "web.main")])
def test_a_component_runs_with_its_own_command_line(monkeypatch, name, module):
    seen = []
    monkeypatch.setattr(importlib.import_module(module), "main", lambda: seen.append(list(sys.argv)))
    monkeypatch.setattr(sys, "argv", list(sys.argv))  # restored afterwards: run_component replaces it
    assert components.run_component(name, ["--no-tls", "--port", "1"]) == 0
    assert seen == [[f"chatly {name}", "--no-tls", "--port", "1"]]


def test_an_unknown_component_is_refused():
    with pytest.raises(SystemExit, match="desconhecido"):
        components.run_component("nada", [])


def test_the_launcher_passes_a_leading_component_name_to_it(monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "run_component", lambda name, argv: calls.append((name, argv)) or 0)
    assert launcher.main(["client", "--name", "ana"]) == 0
    assert calls == [("client", ["--name", "ana"])]
    monkeypatch.setattr(launcher, "run", lambda args, demo=False: calls.append("run") or 0)
    launcher.main(["--no-bot"])  # anything else is the launcher's own options
    assert calls[-1] == "run"


def test_the_default_config_may_be_missing_next_to_a_compiled_program(tmp_path, monkeypatch):
    missing = tmp_path / "config.toml"
    monkeypatch.setattr(config, "DEFAULT_CONFIG_PATH", missing)
    cfg = config.load_config()
    assert cfg.server.port == 5050 and cfg.source == ""
    assert Path(cfg.storage.path) == tmp_path / "data" / "chatly.db"  # still beside the program
    assert Path(cfg.tls.ca) == tmp_path / "certs" / "ca.pem"
    with pytest.raises(FileNotFoundError):
        config.load_config(tmp_path / "other.toml")  # a file that was asked for by name must exist


# ---- stopping a whole process tree ---------------------------------------------------------------


@pytest.mark.skipif(sys.platform != "win32", reason="the process tree is killed with taskkill on Windows")
def test_stopping_a_process_also_stops_what_it_started():
    parent = subprocess.Popen(
        [sys.executable, "-c",
         "import subprocess, sys, time\n"
         "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
         "print(child.pid, flush=True)\n"
         "time.sleep(60)"],
        stdout=subprocess.PIPE, text=True,
    )
    child_pid = int(parent.stdout.readline())
    procs.terminate_tree(parent)
    parent.wait(timeout=10)
    time.sleep(0.5)
    alive = subprocess.run(["tasklist", "/FI", f"PID eq {child_pid}"], capture_output=True, text=True).stdout
    assert str(child_pid) not in alive, "the child process survived"


def test_stopping_a_finished_process_is_harmless():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    procs.terminate_tree(process)


# ---- received files go to an assets folder in the app's own folder ------------------------------


def test_received_files_are_saved_in_assets_beside_the_program_not_in_downloads(monkeypatch, tmp_path):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from client.connection import ChatConnection
    from client.gui import chat_window

    app = QApplication.instance() or QApplication([])  # noqa: F841
    assert chat_window.default_download_dir() == paths.app_dir() / "assets"
    assert "Downloads" not in str(chat_window.default_download_dir())

    window = chat_window.ChatWindow(ChatConnection("127.0.0.1", 1, "ana"))
    assert window.download_dir == paths.app_dir() / "assets"
    window.close()

    # compiled: the folder of the executable
    monkeypatch.setattr(paths, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "chatly.exe"))
    assert chat_window.default_download_dir() == tmp_path.resolve() / "assets"


def test_the_assets_folder_is_not_versioned():
    ignored = (Path(__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "assets/" in ignored and "data/" in ignored


# ---- the compiled program opens only the server window --------------------------------------------


@pytest.fixture
def compiled(monkeypatch, tmp_path):
    """Pretend to be the compiled program, installed in a folder with both executables."""
    (tmp_path / "chatly.exe").write_bytes(b"MZ")
    (tmp_path / "chatly-console.exe").write_bytes(b"MZ")
    monkeypatch.setattr(procs, "FROZEN", True)
    monkeypatch.setattr(launcher, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "chatly.exe"))
    return tmp_path


def test_opened_as_it_is_the_compiled_program_shows_only_the_server_window(compiled, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "run_component", lambda name, argv: calls.append((name, argv)) or 0)
    monkeypatch.setattr(launcher, "run", lambda args, demo=False: calls.append(("launcher", args)) or 0)
    launcher.main([])
    launcher.main(["--no-tls", "--port", "6000", "--config", "x.toml"])  # server options are still server options
    launcher.main(["--headless"])
    assert calls == [("server", []), ("server", ["--no-tls", "--port", "6000", "--config", "x.toml"]), ("server", ["--headless"])]


def test_asking_for_several_programs_still_uses_the_launcher(compiled, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "run_component", lambda name, argv: calls.append(("component", name)) or 0)
    monkeypatch.setattr(launcher, "run", lambda args, demo=False: calls.append(("launcher", args.web)) or 0)
    launcher.main(["--web"])
    launcher.main(["--stub", "--no-tls"])
    launcher.main(["--users", "ana,rui"])
    launcher.main(["--web-port=9100"])
    assert [c[0] for c in calls] == ["launcher"] * 4
    launcher.main(["client", "--name", "ana"])  # a named piece is that piece
    assert calls[-1] == ("component", "client")


def test_from_source_nothing_changes_the_launcher_still_starts_the_server_and_the_bot(monkeypatch):
    monkeypatch.setattr(launcher, "FROZEN", False)
    calls = []
    monkeypatch.setattr(launcher, "run", lambda args, demo=False: calls.append(args.no_bot) or 0)
    launcher.main([])
    assert calls == [False]


def test_helper_processes_use_the_console_build_so_their_output_can_be_read(compiled):
    assert procs.console_executable() == str(compiled / "chatly-console.exe")
    command = procs.module_command("bot.main", "--no-tls")
    assert command == [str(compiled / "chatly-console.exe"), "bot", "--no-tls"]


def test_without_the_console_build_beside_it_the_same_executable_is_used(compiled):
    (compiled / "chatly-console.exe").unlink()
    assert procs.console_executable() == str(compiled / "chatly.exe")


def test_helper_processes_get_no_console_window_and_no_shared_console(monkeypatch):
    seen = {}
    monkeypatch.setattr(procs.subprocess, "Popen", lambda command, **options: seen.update(options) or "process")
    procs.spawn(["x"], capture=False)
    assert seen["stdout"] is procs.subprocess.DEVNULL and seen["stdin"] is procs.subprocess.DEVNULL
    if sys.platform == "win32":
        assert seen["creationflags"] == 0x08000000  # CREATE_NO_WINDOW
    seen.clear()
    procs.spawn(["x"], capture=True)
    assert seen["stdout"] is procs.subprocess.PIPE and seen["stderr"] is procs.subprocess.STDOUT
    assert seen["env"]["PYTHONIOENCODING"] == "utf-8" and seen["encoding"] == "utf-8"


def test_the_output_of_a_helper_process_can_be_read_whole_and_in_utf8():
    process = procs.spawn([sys.executable, "-c", "print('ação', 'çãõ'); import sys; print('erro', file=sys.stderr)"], capture=True)
    output = process.stdout.read()
    process.wait()
    assert "ação çãõ" in output and "erro" in output  # both streams, accents intact


def test_a_program_without_a_console_gets_harmless_standard_streams(monkeypatch):
    for name in ("stdout", "stderr", "stdin"):
        monkeypatch.setattr(sys, name, None)  # what a windowed .exe starts with
    components.ensure_std_streams()
    print("não falha")  # printing, and asking whether it is a terminal (uvicorn does), both work
    sys.stderr.write("também não")
    assert sys.stdout.isatty() is False and sys.stderr.isatty() is False and sys.stdin.read() == ""


def test_output_read_through_a_pipe_is_utf8_even_when_the_environment_is_ignored():
    """A compiled program ignores PYTHONIOENCODING, so the program itself must pick UTF-8 for a pipe."""
    code = "from chatly.components import ensure_std_streams; ensure_std_streams(); print('ação çãõ'); import sys; print('érro', file=sys.stderr)"
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("PYTHON")}
    env["PYTHONIOENCODING"] = "cp1252"  # what a console code page would force
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, cwd=Path(__file__).resolve().parent.parent)
    assert result.stdout.decode("utf-8").strip() == "ação çãõ" and result.stderr.decode("utf-8").strip() == "érro"


def test_a_line_printed_by_a_helper_process_arrives_while_it_is_still_running():
    """Through a pipe Python buffers output; the window must see each line at once, not when the program ends."""
    code = (
        "from chatly.components import ensure_std_streams; ensure_std_streams(); "
        "import time; print('Interface web em http://x:9000'); time.sleep(30)"
    )
    env = {k: v for k, v in __import__("os").environ.items() if not k.startswith("PYTHON")}  # a compiled program ignores them
    process = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        cwd=Path(__file__).resolve().parent.parent,
    )
    try:
        import threading

        line = []
        reader = threading.Thread(target=lambda: line.append(process.stdout.readline()), daemon=True)
        reader.start()
        reader.join(timeout=10)
        assert line and line[0].strip() == "Interface web em http://x:9000", "the line stayed in the buffer"
    finally:
        process.kill()
        process.wait()
