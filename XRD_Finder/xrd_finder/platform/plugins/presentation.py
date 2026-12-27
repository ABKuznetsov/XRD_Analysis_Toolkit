"""Only data crosses the boundary between a panel contribution and a renderer."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Panel:
    section: str

    def __post_init__(self):
        if not isinstance(self.section, str) or not self.section.strip() or len(self.section) > 160:
            raise ValueError("Invalid project section.")


@dataclass(frozen=True)
class PanelDescriptor:
    id: str
    label: str
    section: str


def visible_panels(session):
    from ..methods import allowed
    return tuple(PanelDescriptor(c.id, c.label, c.implementation.section)
                 for entry in session.app.plugins.contributions("panel")
                 if allowed(entry, session.permissions, ("ui.panel.add", "project.read"))
                 for c in (entry.contribution,))

