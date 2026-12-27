"""Noninteractive entry point. Desktop modules are imported only for gui."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import sys

from .frontends import add_options, load_application, start_session, launch
from .frontend_session import FrontendSession
from .interface_model.signal_form import SIGNAL_ACTIONS, SignalForm
from .core.scientific_core_runtime import CORE_VERSION


def parser():
    p = argparse.ArgumentParser(prog="xrd-finder", allow_abbrev=False,
                                epilog="--bundled selects the bundled components before startup.")
    add_options(p)
    sub = p.add_subparsers(dest="command")
    sub.add_parser("info")
    for item in ("diagnostics", "sdk", "methods", "storage", "guide"):
        sub.add_parser(item)
    author = sub.add_parser("plugin-sdk")
    author.add_argument("--areas",default="full")
    author.add_argument("--mode",choices=("ai","human"),default="human")
    author.add_argument("--language",choices=("en","ru"),default="en")
    author.add_argument("--output",type=Path)
    sub.add_parser("repositories").add_argument("--set",nargs="*")
    transfer = sub.add_parser("settings").add_mutually_exclusive_group()
    transfer.add_argument("--set", default="{}")
    transfer.add_argument("--export", type=Path)
    transfer.add_argument("--import-file", type=Path)
    sub.add_parser("shortcuts").add_argument("--set", default="{}")
    sub.add_parser("interface")
    sub.add_parser("form").add_argument("action")
    presets = sub.add_parser("presets", help="List or save named parameter sets")
    presets.add_argument("action")
    presets.add_argument("--save", metavar="NAME")
    presets.add_argument("--params", help="JSON object of field values to save")
    pack = sub.add_parser("language-plugin")
    pack.add_argument("id")
    pack.add_argument("operation",choices=("enable","disable"))
    sub.add_parser("components")
    program = sub.add_parser("program-update").add_mutually_exclusive_group()
    program.add_argument("--install", action="store_true")
    program.add_argument("--rollback", action="store_true")
    sub.add_parser("updates").add_argument("--install", metavar="SHA256")
    install = sub.add_parser("install-plugin")
    install.add_argument("archive", type=Path)
    install.add_argument("--sha256", required=True)
    plugin = sub.add_parser("plugin")
    plugin.add_argument("id")
    plugin.add_argument("operation", choices=("approve", "disable", "rollback", "uninstall"))
    plugin.add_argument("--sha256", required=True)
    component = sub.add_parser("component")
    component.add_argument("part", choices=("shell", "core"))
    component.add_argument("operation", choices=("install", "rollback", "reset"))
    component.add_argument("--file", type=Path)
    component.add_argument("--version")
    component.add_argument("--sha256")
    sub.add_parser("inspect-plugin").add_argument("archive", type=Path)
    sub.add_parser("actions")
    sub.add_parser("find-command").add_argument("query", nargs="?", default="")
    sub.add_parser("show")
    summary = sub.add_parser("series-summary", help="Read saved phase results without refitting")
    summary.add_argument("--series", help="Exact name of one series (default: all)")
    summary.add_argument("--csv", type=Path, help="Also write a new CSV file")
    result = sub.add_parser("export-results")
    result.add_argument("path", type=Path)
    selector = result.add_mutually_exclusive_group()
    selector.add_argument("--index", type=int, default=-1)
    selector.add_argument("--workflow", action="store_true")
    sub.add_parser("verify-results").add_argument("path", type=Path)
    sub.add_parser("history")
    save = sub.add_parser("save")
    save.add_argument("path", type=Path)
    for name, help_text in (("run", "Run an application action"), ("edit", "Apply an edit from the project menu")):
        operation = sub.add_parser(name, help=help_text)
        operation.add_argument("action")
        if name == "run":
            operation.add_argument("--targets", nargs="+", help="Dataset IDs for batch processing")
        operation.add_argument("--params", default="{}", help="JSON object")
        target = operation.add_mutually_exclusive_group()
        if name == "run":
            operation.add_argument("--preset", metavar="NAME", help="Use a saved preset before --params overrides")
            target.add_argument("--preview", action="store_true", help="Inspect a pending change and discard it")
        target.add_argument("--output", type=Path)
        target.add_argument("--save", action="store_true", help="Commit a revision to the opened project")
    gui = sub.add_parser("gui")
    gui.add_argument("--frontend", choices=("qt", "tk", "auto"), default="auto")
    return p


def main(argv=None, *, app=None, root=None):
    args = parser().parse_args(argv)
    host = None
    try:
        if args.command == "verify-results":
            from .io.result_file import result_identity, read_results
            artifacts = read_results(args.path)
            print(json.dumps(dict(records=len(artifacts), identity=asdict(result_identity(artifacts)))))
            return 0
        if app is None:
            app = load_application(args.app)
        elif args.app or args.command == "gui":
            raise ValueError("The application and CLI client have already been selected.")
        host = FrontendSession(app, root=root)
        services = host.maintenance
        client = start_session(host, project=args.project, revision=args.revision, selection=args.select, point=args.point)
        command = args.command or "info"
        def signal_form():
            action = next((a for a in client.spec.actions if a.id == args.action), None)
            if action is None:
                raise ValueError(f"Unknown action: {args.action}")
            return SignalForm(action, host.settings)
        if command == "gui":
            return launch(host, args.frontend)
        from .catalog import diagnostics, sdk, author_guide
        if command == "guide":
            print(author_guide(sdk(host)))
            return 0
        if command=="repositories":
            if not services.github:
                raise ValueError("No repository configured.")
            if args.set is not None:
                services.github.save("\n".join(args.set))
            output = services.github.sources()
        elif command=="plugin-sdk":
            from .interface_model.plugin_author import SDKSelection
            from .interface_model.plugin_center import PluginCenter
            selection = SDKSelection(PluginCenter(host,"cli"))
            selection.language,selection.mode = args.language,args.mode
            for key in args.areas.split(","):
                selection.toggle(key.strip(),True)
            if args.output:
                selection.save(args.output)
                output = dict(exported=str(args.output))
            else:
                print(selection.prompt() if args.mode=="ai" else selection.markdown())
                return 0
        elif command == "sdk":
            output = sdk(host)
        elif command == "methods":
            output = host.methods()
        elif command == "diagnostics":
            output = diagnostics(host)
        elif command == "storage":
            from .core.storage import inventory
            report = inventory(services.profile)
            output = dict(bytes=report.totals, disposable=report.options(), skipped=report.skipped)
        elif command in {"settings", "shortcuts"}:
            changes = json.loads(args.set)
            if not isinstance(changes, dict):
                raise ValueError("Expected a JSON object.")
            if command == "settings" and args.export:
                host.settings.export_bundle(args.export, client.spec)
                output = {"exported": str(args.export)}
            elif command == "settings" and args.import_file:
                host.settings.import_bundle(args.import_file, client.spec)
                output = {"imported": str(args.import_file)}
            elif command == "settings":
                output = asdict(host.settings.update(**changes) if changes else host.preferences)
            else:
                output = host.settings.shortcuts(host.settings.commands, changes or None)
        elif command == "interface":
            output = asdict(client.spec)
        elif command == "info":
            output = {"app_id": app.app_id, "title": app.title, "version": app.version,
                      "profile": str(services.profile.root), "suffix": app.suffix, "core": CORE_VERSION,
                      "actions": [a.id for a in client.spec.actions], "issues": host.issues}
        elif command == "inspect-plugin":
            output = asdict(services.plugins.review(args.archive))
        elif command == "install-plugin":
            output = asdict(services.plugins.install(args.archive, expected_sha256=args.sha256))
        elif command == "plugin":
            services.plugins.change(args.id, args.operation, expected_sha256=args.sha256)
            output = services.inventory()
        elif command == "language-plugin":
            services.set_language_plugin(args.id,args.operation == "enable")
            output = services.inventory()
        elif command == "components":
            output = services.inventory()
        elif command == "component":
            services.components.change(args.part, args.operation, source=args.file, version=args.version,
                                       digest=args.sha256)
            output = services.inventory()
        elif command == "program-update":
            if not services.program:
                raise ValueError("No application update source configured.")
            if args.rollback:
                services.program.rollback()
                output = dict(restart=True)
            else:
                item = services.program.check()
                output = dict(running=host.describe_interface().version, available=asdict(item) if item else None)
                if item and args.install:
                    services.program.install(item)
                    output["restart"] = True
        elif command == "updates":
            output = services.check()
            if services.github and services.github.errors:
                print("\n".join(services.github.errors),file=sys.stderr)
            if args.install:
                services.download(args.install)
                output = services.inventory()
        elif command == "find-command":
            from .interface_model.command_search import find_commands
            output = [asdict(m) for m in find_commands(client.spec, client.current, args.query,
                                                        pins=host.settings.pins())]
        elif command == "presets":
            form = signal_form()
            if args.save is not None:
                form.save(args.save, json.loads(args.params if args.params is not None else "{}"))
            elif args.params is not None:
                raise ValueError("--params requires --save NAME")
            output = form.presets()
        elif command == "form" and args.action in SIGNAL_ACTIONS:
            form = signal_form()
            output = dict(fields=[asdict(spec) for spec in form.action.parameters],
                          presets=form.presets() if form.supports_presets else None)
        elif command == "form":
            output = host.read_records(args.action)
        elif command == "actions":
            output = [{**asdict(a), "unavailable": client.state("action:" + a.id).reason}
                      for a in client.spec.actions]
        elif command == "series-summary":
            table = client.series_summary(args.series)
            if args.csv:
                from .io.tables import export_table
                export_table(args.csv, table.headers, table.rows)
            output = asdict(table)
        elif command == "export-results":
            from .io.result_file import export_results
            output = asdict(export_results(args.path, host.read_run(args.index, workflow=args.workflow)))
        elif command == "history":
            output = [asdict(item) for item in host.history()]
        elif command == "save":
            client.execute("save", dict(path=args.path))
            output = {"saved": str(args.path)}
        else:
            if command in ("run", "edit"):
                params = json.loads(args.params)
                if not isinstance(params, dict):
                    raise ValueError("--params must be a JSON object.")
                if args.save and not args.project:
                    raise ValueError("--save requires --project")
                if command == "run":
                    if args.action in SIGNAL_ACTIONS or args.preset is not None:
                        params = signal_form().normalize(params, preset=args.preset)
                    targets = tuple(args.targets) if args.targets else None
                    if args.preview:
                        receipt = client.send("action:" + args.action, params, targets=targets, preview=True)
                        if receipt.status != "accepted":
                            raise ValueError(receipt.message or receipt.status)
                        result = {"preview": client.current.preview}
                        plot = client.preview_plot()
                        if plot:
                            result["plot"] = plot
                        print(json.dumps(result, ensure_ascii=False))
                        client.execute("discard_preview")
                        return 0
                    client.execute("action:" + args.action, params, targets=targets)
                else:
                    edits = [c.id for c in client.spec.commands_for("project")]
                    if args.action not in edits:
                        raise ValueError(f"Available project edits: {', '.join(edits)}")
                    client.execute(args.action, params)
                if args.output or args.save:
                    client.execute("save", dict(path=args.output))
            output = client.document()
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        if host is not None:
            host.close()
