"""One background check and confirmation flow for both desktop clients."""
from concurrent.futures import Future
import json
from threading import Thread
from time import time

from xrd_finder import __version__
from ..component_store import atomic


def run(window, action):
    host = window.controller.host
    program = host.maintenance.program
    tr = host.text
    startup = action == "startup"
    if not program or getattr(window, "_checking_program", False):
        return
    if startup and (not host.preferences.check_updates or not program.due()):
        return
    restart = tr("Restart Finder to use the selected version.")

    def background(operation, done):
        future = Future()
        window._checking_program = True

        def work():
            try:
                future.set_result(operation())
            except Exception as exc:
                future.set_exception(exc)

        def poll():
            if not future.done():
                window.later(poll)
                return
            window._checking_program = False
            if not startup or operation != check:
                window.status(host.describe_interface().title + "  ·  " + __version__)
            try:
                done(future.result())
            except Exception as exc:
                if not startup or operation != check:
                    window.error(str(exc))

        Thread(target=work, daemon=True).start()
        window.later(poll)

    def check():
        if startup:
            atomic(program.stamp, json.dumps(dict(version=__version__, time=time())).encode())
        return program.check()

    def present(item):
        if item is None:
            if not startup:
                window.update_message(tr("XRD Phase Finder is up to date."))
            return
        native = item.kind == "installer"
        prompt = tr("Download and open the system installer?") if native else tr("Install this Finder update on restart?")
        if window.update_message(f"{prompt}\n\n{item.name}  ·  {item.size_bytes/1048576:.1f} MiB\n{item.summary}\n\n{item.url}", True):
            window.status(tr("Downloading update…"))
            text = tr("Confirm installation in your system.") if native else restart
            background(lambda: program.install(item), lambda _: window.update_message(text))

    if action == "rollback":
        if window.update_message(tr("Restore the previous Finder version on restart?"), True):
            background(program.rollback, lambda _: window.update_message(restart))
    else:
        if not startup:
            window.status(tr("Checking…"))
        background(check, present)
