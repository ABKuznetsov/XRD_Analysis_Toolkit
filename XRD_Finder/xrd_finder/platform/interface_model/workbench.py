"""Compile the shared control tree and selection context with Scientific Core."""
from ..core.scientific_core_runtime import require_scientific_core


def build_plan(spec):
    require_scientific_core()
    from scientific_core import SchemaRef
    from scientific_core.schema import SchemaDescriptor
    from scientific_core.ui_model import ComponentDescriptor, ComponentPort, PropertySpec
    from scientific_core.sdk import Application

    with Application() as app:
        selection = SchemaRef("platform.selection", 1)
        app.schemas.register(SchemaDescriptor(selection, "Selected object and row", "json"))
        ui = app.composition
        selected = ComponentPort("selection", "state", selection)
        ui.context(selected)

        families = {}

        def node(key, *children, sizes=None, linked=False):
            events = tuple(ComponentPort(cmd.replace(":", "."), "event")
                           for cmd in dict(spec.bindings).get(key, ()))
            props = (PropertySpec("sizes", "weights"),) if sizes else ()
            descriptor = ComponentDescriptor(
                key, 1, renderer="none", min_children=len(children), max_children=len(children),
                allowed_children=tuple(families[child["type_id"]] for child in children),
                inputs=(selected,) if linked else (), events=events, properties=props,
            )
            ui.register(descriptor)
            families[key] = descriptor.family
            return dict(instance_id=key, type_id=key, version=1, children=list(children),
                        properties={"sizes": list(sizes)} if sizes else {},
                        bindings={"selection": {"context": "selection"}} if linked else {})

        inspector = node("inspector", *(node(k, linked=True) for k in spec.tabs))
        if spec.workspace:
            table = node("table" if spec.capabilities.tables else "text", linked=True)
            center = (node("center", node("plot", linked=True), table, sizes=spec.workspace.center_sizes)
                      if "plot" in spec.panes else table)
            body = node("workspace", node("project", linked=True), center, inspector, sizes=spec.workspace.sizes)
        else:
            body = node("workspace", node("document"), inspector)
        menus = node("menus", *(node(menu.id) for menu in spec.menus))
        root = node("workbench", menus, node("toolbar"), body, node("jobs"))
        return ui.validate({"format": 1, "root": root})
