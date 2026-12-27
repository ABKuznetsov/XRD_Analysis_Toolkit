"""Select a client only after the application has been defined.

Одна фабрика create_app() возвращает Application с описанием Interface.
Выберите клиент при запуске. Импорт остальных клиентов не требуется.

    run(create_app(), "cli", argv=["interface"])
    run(create_app(), "cli", argv=["run", "calculate", "--params", '{"x": 2}'])
    run(create_app(), "tk")
    run(create_app(), "qt")

Встраиваемый клиент реализует run(host). Ему доступны Interaction(host),
host.describe_interface() и снимки представления. Завершение сессии берёт
на себя платформа. Для работы без окна передайте объект клиента или "cli".
"""
from pathlib import Path

from .application import Application
from .frontend_session import FrontendSession
from .interface_model.interaction import Interaction


def load_application(module=None):
    if module:
        from importlib import import_module
        factory = import_module(module).create_app
    else:
        from .workspace import create_app as factory
    app = factory()
    if not isinstance(app, Application):
        raise ValueError("create_app() must return an Application.")
    return app


def start_session(host, *, project=None, revision=None, selection=None, point=None):
    """Apply the same initial requests for a window, command or embedded client."""
    client = Interaction(host)
    if project is not None:
        client.execute("open", dict(path=project, revision=revision))
    elif revision is not None:
        raise ValueError("A revision requires a project.")
    if selection is not None:
        client.execute("select", dict(key_id=selection))
    if point is not None:
        client.execute("point", dict(index=point))
    return client


def launch(host, frontend):
    if not isinstance(frontend, str):
        return frontend.run(host)
    if frontend not in ("qt", "tk", "auto"):
        raise ValueError(f"Unknown frontend: {frontend}")
    if frontend in ("auto", "qt"):
        try:
            from . import ui
            github = getattr(getattr(host,"maintenance",None),"github",None)
            if github and "xrd.qt" in github.desktop:
                path = github.active("xrd.qt")[1]
                if path and path not in ui.__path__:
                    ui.__path__.insert(0,path)
            from .ui import qt
        except ImportError:
            if frontend == "qt":
                raise
        else:
            return qt.launch(host)
    from .ui import tk
    return tk.launch(host)


def run(app: Application, frontend, *, argv=(), root=None, project=None, revision=None, selection=None, point=None):
    if not isinstance(app, Application):
        raise TypeError("Expected Application.")
    if frontend == "cli":
        from .cli import main
        args = []
        for option, value in (("--project", project), ("--revision", revision), ("--select", selection), ("--point", point)):
            if value is not None:
                args.extend((option, str(value)))
        return main([*args, *argv], app=app, root=root)
    if argv:
        raise ValueError("argv is for the CLI client.")
    host = FrontendSession(app, root=root)
    try:
        start_session(host, project=project, revision=revision, selection=selection, point=point)
        return launch(host, frontend)
    finally:
        host.close()


def add_options(parser):
    parser.add_argument("--app", help="Trusted Python module exporting create_app()")
    parser.add_argument("--project", type=Path, help="Existing project to open")
    parser.add_argument("--point", type=int, help="Active row (zero-based)")
    parser.add_argument("--select", help="Active dataset ID")
    parser.add_argument("--revision", type=int, help="Open a historical revision")


def main(argv=None):
    """Route the existing gui syntax without importing the command client."""
    import argparse
    import sys
    argv = sys.argv[1:] if argv is None else argv
    if "gui" in argv:
        parser = argparse.ArgumentParser(prog="xrd-finder", add_help=False, allow_abbrev=False)
        add_options(parser)
        options, rest = parser.parse_known_args(argv)
        if rest[:1] == ["gui"]:
            gui = argparse.ArgumentParser(prog="xrd-finder gui", allow_abbrev=False)
            gui.add_argument("--frontend", choices=("qt", "tk", "auto"), default="auto")
            settings = gui.parse_args(rest[1:])
            try:
                return run(load_application(options.app), settings.frontend, project=options.project,
                           revision=options.revision, selection=options.select, point=options.point)
            except Exception as exc:
                print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
                return 1
    from .cli import main as command_client
    return command_client(argv)
