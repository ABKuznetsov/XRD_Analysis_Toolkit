"""Finder 1.7.8 workspace colors. The publication canvas has its own palette."""
BRAND_ACCENT = "#087f69"
BRAND_ACCENT_BORDER = "#119b7f"
BRAND_BLUE = "#2c6492"
EDIT = "#a62e45"


def palette(dark):
    if dark:
        colors = dict(bg="#02040b", panel="#030813", alt="#060f20", text="#e6edf7",
                      muted="#a0b1cb", border="#223551", selected="#173e38", input="#02060f",
                      header="#060f20", hover="#060f20", link="#6cdac1", cell_border="#30496b")
    else:
        colors = dict(bg="#f5f8ff", panel="#ffffff", alt="#f0f5ff", text="#263752",
                      muted="#60718c", border="#d4deef", selected="#e0f2ed", input="#ffffff",
                      header="#eaf0fb", hover="#e6eefb", link="#087f69", cell_border="#bdcce3")
    return dict(colors, accent=BRAND_ACCENT, button=colors["alt"], button_hover=colors["hover"],
                button_border=colors["border"], button_pressed=colors["selected"],
                button_emphasis=colors["selected"], button_emphasis_hover=colors["hover"],
                button_emphasis_border=BRAND_ACCENT_BORDER, match="#e5f0fc", residual="#e2f4eb",
                warning="#fff0cf", error="#fce8ed", semantic_text="#202124")
