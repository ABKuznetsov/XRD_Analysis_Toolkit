"""Application-owned help topics and resumable lessons independent of a renderer."""
from dataclasses import dataclass
import json

from ..component_store import atomic


@dataclass(frozen=True)
class Step:
    id: str
    target: str
    title: str
    task: str
    check: str = ""


TOPICS = {
    "new": ("Новый проект", "Создаёт пустой документ. Сначала можно сохранить текущий."),
    "open": ("Открыть", "Выберите файл проекта. Формат задаёт приложение."),
    "save": ("Сохранение", "Записывает текущую версию. Предыдущие версии доступны в меню проекта."),
    "undo": ("Отмена", "Вернитесь к предыдущему состоянию проекта."),
    "redo": ("Повтор", "Повторите отменённую правку до следующего изменения."),
    "project": ("Дерево проекта", "Выберите объект. Его данные появятся в центре, параметры и свойства справа."),
    "plot": ("Рабочая область", "Щёлкните у точки или в ячейке карты, чтобы увидеть связанную строку таблицы."),
    "table": ("Таблица", "Выберите строку, чтобы отметить соответствующую точку на графике или карте."),
    "parameters": ("Параметры", "Проверьте значения полей и запустите действие для выбранного объекта."),
    "compare": ("Сравнение", "Покажите на одном графике все кривые проекта. Активная линия толще остальных."),
    "grid": ("Сетка", "Переключите координатную сетку графика."),
    "figure": ("Экспорт рисунка", "Сохраните текущее представление без служебного маркера."),
    "csv": ("Экспорт таблицы", "Запишите все строки активного набора в новый CSV."),
}

STEPS = (
    Step("data", "project", "Добавьте данные", "Импортируйте таблицу или откройте пример.", "selection"),
    Step("point", "table", "Выберите точку", "Щёлкните любую строку, кроме первой. Найдите маркер.", "point"),
    Step("edit", "parameters", "Выполните действие", "Измените параметры и примените действие.", "change"),
    Step("save", "save", "Сохраните проект", "Запишите изменения и откройте историю версий.", "saved"),
)


def topics(spec, extra):
    result = dict(TOPICS)
    for action in spec.actions:
        result["action:" + action.id] = (action.label, action.description or action.label)
    result.update(extra)
    return result


class Guide:
    def __init__(self, path, steps):
        self.path = path
        self.steps = steps
        self.paused = False
        self.index = 0
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            self.index = [s.id for s in steps].index(data["id"])
            self.paused = data.get("paused") is True
        except (OSError, ValueError, KeyError, TypeError):
            pass

    @property
    def step(self):
        return self.steps[self.index]

    def ready(self, view):
        check = self.step.check
        if check == "selection":
            return bool(view.selection)
        if check == "point":
            return bool(view.point)
        if check == "saved":
            return view.project_has_path and not view.project_modified
        if check == "change":
            return any(e.kind == "change" and e.action_id not in {"data.demo", "data.import"} for e in view.events)
        return not check or any(e.action_id == check for e in view.events)

    def move(self, action, view):
        complete = False
        if action == "pause":
            self.paused = not self.paused
        elif self.paused:
            return False
        elif action == "previous":
            self.index = max(0, self.index-1)
        elif action in ("skip", "next"):
            if action == "next" and not self.ready(view):
                return False
            complete = self.index == len(self.steps)-1
            self.index = 0 if complete else self.index+1
        else:
            raise ValueError("Unknown lesson command.")
        atomic(self.path, json.dumps(dict(id=self.step.id, paused=self.paused)).encode())
        return complete
