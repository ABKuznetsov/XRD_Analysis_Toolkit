"""Data-only language packs. Only UI-owned strings are translated."""
import json
from pathlib import Path
from dataclasses import replace
from ..plugins import Contribution, Plugin


def language_plugin(directory):
    directory = Path(directory)
    meta = json.loads((directory/"plugin.json").read_text(encoding="utf8"))
    if meta["api"] != 1 or meta["slot"] != "ui.language":
        raise ValueError("Unsupported language pack.")
    messages = json.loads((directory/"messages.json").read_text(encoding="utf8"))
    if not isinstance(messages, dict) or not all(isinstance(s,str) for s in messages.values()):
        raise ValueError("Invalid language dictionary.")
    return Plugin(meta["id"], meta["version"], (Contribution("ui.language",meta["language"],meta["name"],messages),))


def localize_workbench(spec, tr):
    catalog = spec.catalog
    workspace = spec.workspace
    if not catalog or not catalog.workbench:
        return spec
    board = catalog.workbench
    board = replace(board, title=tr(board.title), structures=tr(board.structures),
        toolbar=tuple(tuple((k,tr(label),icon,compact) for k,label,icon,compact in group) for group in board.toolbar),
        aspects=tuple(map(tr,board.aspects)),
        labels=tuple((k,tr(label)) for k,label in board.labels),
        filters=tuple((key,tr(a),tr(b),x,y,z) for key,a,b,x,y,z in board.filters),
        reference_menu=tuple((k,tr(label),role) for k,label,role in board.reference_menu),
        phase_menu=tuple((k,tr(label),role) for k,label,role in board.phase_menu),
        candidate_menu=tuple((k,tr(label),role) for k,label,role in board.candidate_menu),
        plot_menu=tuple((k,tr(title)) for k,title in board.plot_menu))
    catalog = replace(catalog, workbench=board, title=tr(catalog.title), results_title=tr(catalog.results_title),
                      selected_title=tr(catalog.selected_title), detail_title=tr(catalog.detail_title),
                      columns=tuple(map(tr,catalog.columns)),selected_columns=tuple(map(tr,catalog.selected_columns)))
    controls = workspace.plot_controls
    workspace = replace(workspace,tree_title=tr(workspace.tree_title),table_title=tr(workspace.table_title),
                        inspector_title=tr(workspace.inspector_title),y_label=tr(workspace.y_label),
                        plot_controls=replace(controls,**{k:tr(v) for k,v in vars(controls).items()}))
    def action(a):
        editor = a.editor
        if editor:
            editor = replace(editor, pages=tuple((k,tr(title)) for k,title in editor.pages))
        return replace(a,label=tr(a.label),group=tr(a.group),description=tr(a.description),editor=editor,
                       parameters=tuple(replace(p,label=tr(p.label)) for p in a.parameters))
    return replace(spec,workspace=workspace,catalog=catalog,
                   actions=tuple(action(a) for a in spec.actions),
                   commands=tuple(replace(c,label=tr(c.label)) for c in spec.commands),
                   menus=tuple(replace(m,label=tr(m.label)) for m in spec.menus))
