"""Portable authoring documents from shipped contracts. No project, credentials or profile paths."""
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
import json
from zipfile import ZipFile, ZIP_DEFLATED

AREAS = {
    "language": ("Interface language","Язык интерфейса"),
    "ui": ("Shell and interface","Оболочка и интерфейс"),
    "match": ("Phase identification and databases","Поиск фаз и базы данных"),
    "signal": ("Pattern processing","Обработка дифрактограмм"),
    "science": ("Diffraction analysis","Анализ дифрактограмм"),
    "data": ("Data import and export","Импорт и экспорт данных"),
    "plots": ("Visualization and plots","Визуализация и графики"),
    "custom": ("Scientific calculations and models","Научные расчёты и модели"),
    "workflow": ("Automation and workflows","Автоматизация и рабочие процессы"),
}
GROUPS = {
    "ui":"rename_phase phase_color metadata order",
    "match":"search weak_gain profile_score score accept replace remove restore_phase clear pdf2 online prepare_online download_cod index load_library save_library card export_candidates",
    "signal":"peaks restore snr measure process zero align display_zero resolve_alignment manual add_peak edit_peak delete_peak",
    "science":"fit size cell atom peak_profile profile save_instrument instrument wavelength calibrate copy_instrument",
    "data":"cif reference save_cif export_candidate project_cif project_add project_keep project_use project_remove merge metadata note",
    "plots":"overlay clear_overlay simulate simulate_all total_profile phase_color",
    "custom":"fit measure snr",
    "workflow":"new_series copy_series copy_instrument order",
}
HELP = {
    "language": ("The English UI uses plain labels. Keep plugin strings in a local dictionary. The official xrd.ru pack is a data-only string mapping.",
                 "В английском интерфейсе используются исходные подписи. Переводы плагина храните в отдельном словаре. Официальный пакет xrd.ru содержит пары строк."),
    "ui": ("Use an action for a command or Panel(section) for a read-only project section. Enabled actions appear in Plugins → Plugin tools after restart.",
           "Для команды создайте действие, для чтения раздела проекта используйте Panel(section). После перезапуска команды видны в меню инструментов плагинов."),
    "match": ("Match and Gain are suggestions. Never auto-accept a phase. Source providers expose search and fetch. Registration alone does not replace Finder ranking.",
              "Match и Gain помогают выбирать фазы. Выбор подтверждает пользователь. Источник реализует search и fetch. Регистрация источника сохраняет штатное ранжирование."),
    "signal": ("Find the selected row by id in state['series']. Use x in degrees 2θ and y for intensity. Preserve the original and validate lengths, units and finite values.",
               "Найдите запись в state['series'] по id. Ось x задана в градусах 2θ, y содержит интенсивность. Сохраните исходные данные, проверьте длины, единицы и конечность чисел."),
    "science": ("Report wavelengths in Å and widths in degrees 2θ. Distinguish intensity from weight fraction. Validate predictions on known patterns.",
                "Указывайте длину волны в Å и ширину в градусах 2θ. Отделяйте интенсивность от массовой доли. Проверяйте прогноз на известных образцах."),
    "data": ("For interactive imports use FileParameter and an action. A registered codec requires an explicit suffix and a caller. Never overwrite a source measurement.",
             "Для импорта используйте FileParameter и действие. Зарегистрированному кодеку нужны расширение и явный вызов. Сохраняйте исходное измерение."),
    "plots": ("Publish a derived series or a result panel. Keep display transforms separate from the input. All phase contributions in a mixture share one baseline.",
              "Публикуйте расчётную серию или панель результатов. Отделяйте отображение от исходных данных. Все вклады в смесь имеют одну базовую линию."),
    "custom": ("Use Method for a typed computation. calculate(arguments, params) returns a mapping of named outputs. Declare caching only for deterministic calculations.",
               "Типизированный расчёт задаёт Method. Функция calculate(arguments, params) возвращает словарь именованных выходов. Кэш допустим для воспроизводимых вычислений."),
    "workflow": ("Declare method identity, typed input and output ports, parameters and units. Test a single input before batch use. Recipes may call registered methods only.",
                 "Задайте идентификатор метода, типы входов и выходов, параметры и единицы. Проверьте одиночный расчёт до пакетного. В сценариях вызывайте зарегистрированные методы.")
}
SLOTS = {
    "action":("xrd_finder.platform.Action(id, label, handler, parameters=(), selected=False)","handler(state, params) -> None",
              ["project.read","project.write","ui.action.invoke"]),
    "panel":("xrd_finder.platform.plugins.presentation.Panel(section)","read-only section",["project.read","ui.panel.add"]),
    "method":("xrd_finder.platform.workflow.runtime.Method(identity, inputs, outputs, calculate)","calculate(arguments, params) -> dict",
              ["project.read","project.write","ui.action.invoke"]),
    "source":("provider","search + fetch",[]),
    "importer":("callable","options.suffix = .ext",[]),
    "exporter":("callable","options.suffix = .ext",[]),
}
EXTRA = {"ui":["panel"],"match":["source"],"signal":["method"],"science":["method"],
         "data":["importer","exporter","source"],"plots":["panel"],"custom":["method","panel"],"workflow":["method"]}
MODES = ("With AI","On your own")
INSTRUCTIONS = ("Choose sections and copy the prompt with the SDK, or save the JSON contract.",
                "Choose sections and save the guide with the source example and packaging instructions.")


class SDKSelection:
    def __init__(self, center):
        self.center = center
        self.mode = "ai"
        self.language = "ru" if center.russian else "en"
        self.selected = set()

    def toggle(self,key,checked):
        if key=="full":
            self.selected = set(AREAS) if checked else set()
        elif key in AREAS:
            (self.selected.add if checked else self.selected.discard)(key)
        else:
            raise ValueError(f"Unknown SDK section {key}")

    def data(self):
        if not self.selected:
            raise ValueError("Select SDK sections.")
        ru = self.language=="ru"
        host = self.center.host
        spec = self.center.spec
        sections = {}
        # Read original declarations, never saved form values or third-party project data.
        for key in AREAS:
            if key not in self.selected:
                continue
            ids = {"xrd."+a for a in GROUPS.get(key,"").split()}
            actions = []
            for a in host.sdk_actions:
                if a.id in ids or (key=="data" and a.id.startswith("data.")) or (key=="workflow" and a.batch):
                    actions.append(dict(id=a.id,label=a.label,selected=a.selected,optional_selection=a.optional_selection,
                        preview=a.preview,batch=a.batch,parameters=[asdict(p) for p in a.parameters]))
            sections[key] = dict(title=AREAS[key][ru],notes=HELP[key][ru],actions=actions,
                contracts={k:dict(api=SLOTS[k][0],entry=SLOTS[k][1],permissions=SLOTS[k][2])
                           for k in ["action",*EXTRA.get(key,[])]})
            if key=="workflow":
                from ..workflow.artifacts import ARTIFACT_KINDS
                from ..io.workflow_recipe import WORKFLOW_FORMAT, WORKFLOW_FORMAT_VERSION
                sections[key].update(kinds=sorted(ARTIFACT_KINDS),recipe=[WORKFLOW_FORMAT,WORKFLOW_FORMAT_VERSION])
        sample = BytesIO()
        self.center.template(sample)
        with ZipFile(sample) as z:
            files = {k:z.read(k).decode() for k in z.namelist()}
        return dict(schema=1, application=spec.app_id, title=spec.title, version=spec.version,api_version=1,
                    language=self.language, runtime="trusted_python", sections=sections, example=files,
                    project_storage=dict(scope="XPFF/plugin_data/<plugin_id>", lifetime="action",
                        api="xrd_finder.platform.plugins.project_storage.current_storage",
                        methods=["put_json(name, value, *, schema_version=1)",
                                 "get_json(name, default=None, *, schema_version=1)",
                                 "list()", "read(name, offset, size)", "remove(name)",
                                 "put(name, blocks, *, format_id, schema_version, metadata=None)"],
                        block_bytes=1048576, permissions=["project.read", "project.write"]))

    def json(self):
        return json.dumps(self.data(),ensure_ascii=False,indent=2,allow_nan=False)

    def prompt(self):
        ask = ("Создай плагин XRD Phase Finder по этому SDK. Задача [описание]. Вход [формат и единицы]. "
               "Результат [пример]. Укажи разрешения, проверочный пример и ограничения. Верни исходники plugin.json "
               "и payload/__init__.py, инструкцию сборки и проверенный ZIP, если возможно."
               if self.language=="ru" else
               "Build an XRD Phase Finder plugin using this SDK. Task [describe]. Input [format and units]. "
               "Output [example]. Include permissions, a test and limitations. Return plugin.json, payload/__init__.py, "
               "build instructions and a tested ZIP if possible.")
        return ask+"\n\n"+self.json()

    def markdown(self):
        data = self.data()
        ru = self.language=="ru"
        lines = [f"# {data['title']} {data['version']} · Plugin SDK", "",
            ("Оставьте в plugin.json список sources. Упаковщик вычисляет контрольные суммы. После установки проверьте разрешения и включайте только доверенный Python-код." if ru else
             "List sources in plugin.json. The packer computes checksums. Review permissions and enable only trusted Python code."), "",
            "`python -m xrd_finder.platform.plugins.pack . ../sample-tool.zip`",""]
        storage = data["project_storage"]
        lines += [("## Данные плагина в XPFF" if ru else "## Plugin data in XPFF"), "",
                  ("Внутри команды вызовите current_storage(). У каждого плагина свой раздел по ID. "
                   "Храните здесь параметры проекта и результаты. Для отдельных измерений используйте ID строки. "
                   "Двоичные вложения передавайте блоками до 1 МиБ. Не сохраняйте пароли и токены."
                   if ru else "Call current_storage() inside an action. Each plugin ID owns a separate namespace. "
                   "Use it for project settings and results. Key per-scan data by row ID. "
                   "Supply binary assets in blocks up to 1 MiB. Keep credentials outside projects."),
                  "", "~~~python", "from xrd_finder.platform.plugins.project_storage import current_storage",
                  "store = current_storage()", 'config = store.get_json("settings", {})',
                  'store.put_json("settings", config, schema_version=1)', "~~~", ""]
        lines.extend("- `"+method+"`" for method in storage["methods"])
        lines.append("")
        for entry in data["sections"].values():
            lines.extend(["## "+entry["title"],"",entry["notes"],""])
            for name,c in entry["contracts"].items():
                lines.extend([f"- **{name}** · `{c['api']}` · `{c['entry']}` · "+", ".join(c["permissions"])])
            if "kinds" in entry:
                lines += ["", ", ".join(entry["kinds"])]
            for a in entry["actions"]:
                lines += ["",f"### `{a['id']}` · {a['label']}",""]
                for p in a["parameters"]:
                    keys = ("kind","default","minimum","maximum","choices","extensions","required")
                    fields = " · ".join(f"{k}={p[k]}" for k in keys if k in p)
                    lines.append(f"- `{p['id']}` · {p['label']} · {fields}")
            lines.append("")
        for name,body in data["example"].items():
            if name!="README.md":
                lines.extend(["## "+name,"","```"+("json" if name.endswith("json") else "python"),body,"```",""])
        return "\n".join(lines)

    def save(self,path):
        path = Path(path)
        if path.suffix.lower()==".zip":
            data = self.data()
            with ZipFile(path,"x",ZIP_DEFLATED) as z:
                z.writestr("SDK.md",self.markdown())
                z.writestr("sdk.json",self.json())
                if self.mode=="ai":
                    z.writestr("prompt.txt",self.prompt())
                for name,body in data["example"].items():
                    z.writestr("example/"+name,body)
        else:
            content = {".md":self.markdown,".json":self.json,".txt":self.prompt}.get(path.suffix.lower())
            if not content:
                raise ValueError("Expected .zip, .md, .json or .txt")
            text = content()
            with path.open("x",encoding="utf-8") as f:
                f.write(text)
