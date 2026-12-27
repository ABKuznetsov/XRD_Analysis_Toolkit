"""Owner-thread presentation shared by native, embedded and headless clients."""
from __future__ import annotations

from dataclasses import dataclass, fields
import logging

from .frontend import FrontendCommand, FrontendCommandReceipt, FrontendHost, FrontendPatch, FrontendView
from .standard import FrontendCapabilities


@dataclass(frozen=True, slots=True)
class ControlState:
    reason: str = ""
    checked: bool | None = None

    @property
    def enabled(self):
        return not self.reason


@dataclass(frozen=True, slots=True)
class Update:
    view: FrontendView
    patch: FrontendPatch

    @property
    def needs_data(self):
        return self.patch.affects("data_revision", "selection", "visible_ids", "compare") or (self.view.compare and self.patch.affects("checked_ids"))


class Interaction:
    """Общий слой взаимодействия. Создайте по экземпляру на представление.

    Окно или встраиваемая панель получает FrontendHost и строит элементы по
    spec.actions, spec.commands и spec.bindings. Пример для панели без холста
    и таблицы, где render и read_index задаёт вызывающий код.

        client = Interaction(host, FrontendCapabilities(canvas=False, tables=False))
        render(client.current)
        stop = client.subscribe(lambda u: render(u.view), "selection", "point")
        pick = client.bind("text", "point", values=lambda: {"index": read_index()})
        receipt = pick()
        stop()

    send обновляет текущий снимок. Вызывайте sync в потоке владельца для
    фоновых задач и изменений от других клиентов. Подписчик получает одно
    изменение относительно своего последнего снимка, включая источник в
    update.view.source. При update.needs_data можно обновить ряды через rows().
    Команды из обработчика уведомления блокируются для защиты от зацикливания.
    Устаревшие правки требуют нового действия пользователя.

    select_many принимает ids и необязательный active. point принимает index
    от нуля и необязательный key_id. Для сравнения задайте compare с value=True
    и списком ids дополнительных кривых. Без списка видны все кривые.
    Групповой запуск использует send("action:...", params, batch=True).
    Флаги background и preview включают фоновую работу и предпросмотр.
    Итог предпросмотра подтверждают accept_preview или discard_preview.
    """

    def __init__(self, host: FrontendHost, capabilities=FrontendCapabilities()):
        self.host = host
        self.spec = host.describe_interface(capabilities)
        self.current = host.read_view()
        self._listeners = {}
        self._notifying = False

    def subscribe(self, listener, *names):
        """Observe changes to any named view field. Returns an idempotent unsubscribe function."""
        unknown = set(names) - {f.name for f in fields(FrontendView)}
        if unknown:
            raise ValueError(f"Unknown view fields: {sorted(unknown)}")
        token = object()
        self._listeners[token] = (listener, names)
        return lambda: self._listeners.pop(token, None)

    def sync(self):
        if self._notifying:
            return None
        before = self.current
        patch = self.host.read_patch(before.revision)
        if patch is None:
            return None
        self.current = patch.apply(before)
        # Another client may have advanced the host several times between frames.
        if patch.base_revision is None:
            patch = FrontendPatch.between(before, self.current)
        update = Update(self.current, patch)
        self._notifying = True
        try:
            for token, (listener, names) in tuple(self._listeners.items()):
                if token in self._listeners and (not names or "revision" in names or patch.affects(*names)):
                    try:
                        listener(update)
                    except Exception:
                        logging.getLogger(__name__).exception("Frontend listener failed")
        finally:
            self._notifying = False
        return update

    def state(self, key, *, source=None, batch=False, targets=None):
        view = self.current
        checked = getattr(view, key) if key in ("grid", "compare") else None
        reason = dict(view.unavailable).get(key, "")
        if targets and key.startswith("action:") and view.selection not in targets:
            # The host validates each explicit target against the application.
            reason = ""
        if source is not None and not self.spec.accepts(source, key):
            reason = f"No binding for {source} / {key}"
        elif not any(key in keys for _, keys in self.spec.bindings):
            reason = "Команда недоступна в этом интерфейсе."
        elif view.job and key != "cancel":
            reason = "Дождитесь завершения задачи."
        elif view.preview and key not in ("accept_preview", "discard_preview"):
            reason = "Примените или отмените предпросмотр."
        elif not reason and (batch or targets is not None):
            action = next((a for a in self.spec.actions if key == "action:" + a.id), None)
            ids = view.selected_ids if batch else targets
            if not action or not action.batch or not ids:
                reason = "Пакетная обработка недоступна."
            elif action.input_kind:
                selected = set(ids)
                required = "image" if action.input_kind == "grid" else "curve"
                if any(i.kind != required for i in view.project_tree if i.id in selected):
                    reason = "В пакет попали неподходящие наборы данных."
        elif key == "save" and not view.project_has_path and not self.spec.capabilities.file_picker:
            reason = "Для нового проекта требуется путь."
        return ControlState(reason, checked)

    def send(self, key, parameters=None, *, source=None, background=False, preview=False,
             targets=None, batch=False, expected_revision=None):
        """Dispatch against the displayed revision. Never replay a stale edit."""
        if self._notifying:
            return FrontendCommandReceipt("rejected", message="Идёт обновление представления.")
        view = self.current
        if batch and targets is not None:
            raise ValueError("Choose either the selection or explicit targets.")
        if targets is not None:
            targets = tuple(targets)
        state = self.state(key, source=source, batch=batch, targets=targets)
        revision = view.revision if expected_revision is None else expected_revision
        if revision != view.revision:
            return FrontendCommandReceipt("stale", message="Представление изменилось.")
        if not state.enabled:
            self.sync()
            return FrontendCommandReceipt("rejected", message=state.reason)
        command = FrontendCommand(
            key, revision, parameters, source, background, preview, view.selected_ids if batch else targets,
            self.spec.capabilities, view.job.id if key == "cancel" and view.job else None,
        )
        receipt = self.host.submit(command)
        self.sync()
        return receipt

    def execute(self, key, parameters=None, *, targets=None):
        """Synchronous command for scripts and other clients without a widget event."""
        receipt = self.send(key, parameters, targets=targets)
        if receipt.status != "accepted":
            raise ValueError(receipt.message or receipt.status)
        return self.current

    def document(self):
        """Explicit full export. Interactive views normally request only visible rows."""
        import json
        data = {key: json.loads(value) if key in ("plugin_data", "method_runs") else self.host.read_section(key)
                for key, value in self.current.sections}
        if self.spec.workspace:
            data[self.spec.workspace.section] = [self.host.read_data(i.id) for i in self.current.project_tree]
        return data

    def bind(self, source, key, *, values=None, **options):
        """Ignore native event arguments. Read live values only when the command is enabled."""
        if not self.spec.accepts(source, key):
            raise ValueError(f"No binding for {source} / {key}")

        def trigger(*_args, **_kwargs):
            revision = self.current.revision
            enabled = self.state(key, source=source, batch=options.get("batch", False)).enabled
            params = values() if values and enabled and not self._notifying else None
            return self.send(key, params, source=source, expected_revision=revision, **options)
        return trigger

    def rows(self):
        """Materialize only visible arrays. Other datasets provide tree metadata."""
        visible = set(self.current.visible_ids)
        return [self.host.read_data(i.id, stop=None if i.id in visible else 0)
                for i in self.current.project_tree]

    def read_point(self):
        """Read a single row of the active series or map, including metadata and units."""
        key, index = self.current.selection, self.current.point
        if key is None or index is None:
            return None
        row = self.host.read_data(key, start=index, stop=index + 1)
        return {k: v[0] if k in ("x", "y", "z") else v for k, v in row.items()}

    def preview_plot(self):
        """Return the optional curves for the pending action."""
        return self.host.preview_plot()

    def series_summary(self, series=None):
        """A read-only query shared by the File menu and the CLI."""
        self.sync()
        control = self.state("series_summary")
        if not control.enabled:
            raise ValueError(control.reason)
        return self.host.series_summary(series)

    def tables(self, section="results"):
        """Get display tables with their column captions, units, row filters and text export."""
        from .results import result_tables
        return result_tables(self.contents()[0].get(section, ""), getattr(self.host, "text", str))

    def describe_item(self, item):
        tr = getattr(self.host, "text", str)
        if not item:
            return tr("No selected data")
        from ..data_tools import inspect_values
        lines = [item["name"], f"{tr('Points')}    {len(item['x'])}"]
        if "shape" in item:
            lines.append("Размер    " + " × ".join(map(str, item["shape"])))
        for k in ("x", "y", "z"):
            if k in item:
                values = inspect_values(item[k])
                lines.append(f"{k.upper()}    {values['minimum']:.6g} … {values['maximum']:.6g}")
                if values["missing"]:
                    lines.append(f"Пропуски    {values['missing']}")
        details = item.get("presentation", {}).get("details")
        if details:
            lines.extend(["", details])
        else:
            lines.extend(["", *[f"{k}    {v}" for k, v in item.get("metadata", {}).items()]])
        return "\n".join(lines)

    def contents(self):
        """Apply display overrides and prioritize the section requested by the last action."""
        view = self.current
        contents = dict((*view.sections, *view.previews))
        event = view.events[-1] if view.events else None
        reveal = next((a.reveal for a in self.spec.actions if event and a.id == event.action_id), "")
        if reveal and reveal in contents:
            return {reveal: contents[reveal], **contents}, reveal
        return contents, ""
