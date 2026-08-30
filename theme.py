from __future__ import annotations

from tkinter import ttk


class Theme:
    SHELL = "#20242A"
    PANEL = "#2A3038"
    PANEL_ALT = "#252B32"
    FIELD = "#171B20"
    BORDER = "#3B424C"
    TEXT = "#E6E9ED"
    MUTED = "#AEB6C2"
    DIM = "#7F8996"
    BLUE = "#2E7CCB"
    BLUE_ACTIVE = "#3D8DDF"
    GREEN = "#36A269"
    AMBER = "#D6A13A"
    RED = "#D9534F"
    RED_ACTIVE = "#E56560"
    PLOT_BG = "#FBFCFD"
    PLOT_GRID = "#D8DDE3"
    PLOT_TEXT = "#26313D"
    FONT = "Segoe UI"
    MONO_FONT = "Cascadia Mono"


def apply_theme(root) -> ttk.Style:
    root.configure(background=Theme.SHELL)
    style = ttk.Style(root)
    style.theme_use("clam")

    style.configure(".", font=(Theme.FONT, 9), background=Theme.SHELL, foreground=Theme.TEXT)
    style.configure("Shell.TFrame", background=Theme.SHELL)
    style.configure("Panel.TFrame", background=Theme.PANEL)
    style.configure("PanelAlt.TFrame", background=Theme.PANEL_ALT)
    style.configure("Section.TFrame", background=Theme.PANEL, relief="solid", borderwidth=1)
    style.configure("Toolbar.TFrame", background=Theme.PANEL_ALT)
    style.configure("StatusBar.TFrame", background=Theme.PANEL_ALT)

    style.configure("TLabel", background=Theme.SHELL, foreground=Theme.TEXT)
    style.configure("Panel.TLabel", background=Theme.PANEL, foreground=Theme.TEXT)
    style.configure("AppTitle.TLabel", background=Theme.SHELL, foreground=Theme.TEXT, font=(Theme.FONT, 14, "bold"))
    style.configure("AppSubTitle.TLabel", background=Theme.SHELL, foreground=Theme.MUTED, font=(Theme.FONT, 9))
    style.configure("SectionTitle.TLabel", background=Theme.PANEL, foreground=Theme.MUTED, font=(Theme.FONT, 9, "bold"))
    style.configure("ControlLabel.TLabel", background=Theme.PANEL, foreground=Theme.DIM, font=(Theme.FONT, 8, "bold"))
    style.configure("Value.TLabel", background=Theme.PANEL, foreground=Theme.TEXT, font=(Theme.FONT, 9, "bold"))
    style.configure("Muted.TLabel", background=Theme.PANEL, foreground=Theme.MUTED)
    style.configure("PanelAltTitle.TLabel", background=Theme.PANEL_ALT, foreground=Theme.DIM, font=(Theme.FONT, 8, "bold"))
    style.configure("PanelAltValue.TLabel", background=Theme.PANEL_ALT, foreground=Theme.TEXT, font=(Theme.FONT, 9))
    style.configure("Status.TLabel", background=Theme.PANEL_ALT, foreground=Theme.MUTED, padding=(8, 4))

    style.configure("TButton", background=Theme.PANEL_ALT, foreground=Theme.TEXT, bordercolor=Theme.BORDER, padding=(10, 6))
    style.map("TButton", background=[("active", Theme.BORDER), ("disabled", Theme.PANEL)], foreground=[("disabled", Theme.DIM)])
    style.configure("Primary.TButton", background=Theme.BLUE, foreground="#FFFFFF", bordercolor=Theme.BLUE, font=(Theme.FONT, 9, "bold"), padding=(14, 7))
    style.map("Primary.TButton", background=[("active", Theme.BLUE_ACTIVE), ("disabled", Theme.BORDER)])
    style.configure("Danger.TButton", background=Theme.RED, foreground="#FFFFFF", bordercolor=Theme.RED, font=(Theme.FONT, 9, "bold"), padding=(12, 7))
    style.map("Danger.TButton", background=[("active", Theme.RED_ACTIVE), ("disabled", Theme.BORDER)])
    style.configure("Subtle.TButton", background=Theme.PANEL, foreground=Theme.MUTED, bordercolor=Theme.BORDER, padding=(8, 5))
    style.map("Subtle.TButton", background=[("active", Theme.PANEL_ALT)], foreground=[("active", Theme.TEXT)])

    for widget in ("TEntry", "TCombobox", "TSpinbox"):
        style.configure(widget, fieldbackground=Theme.FIELD, background=Theme.FIELD, foreground=Theme.TEXT, bordercolor=Theme.BORDER, arrowcolor=Theme.MUTED, insertcolor=Theme.TEXT, padding=5)
        style.map(widget, fieldbackground=[("readonly", Theme.FIELD)], foreground=[("readonly", Theme.TEXT)], bordercolor=[("focus", Theme.BLUE)])

    style.configure("Treeview", background=Theme.PANEL_ALT, fieldbackground=Theme.PANEL_ALT, foreground=Theme.TEXT, bordercolor=Theme.BORDER, rowheight=28)
    style.configure("Treeview.Heading", background=Theme.PANEL, foreground=Theme.MUTED, bordercolor=Theme.BORDER, font=(Theme.FONT, 8, "bold"), padding=(6, 5))
    style.map("Treeview", background=[("selected", Theme.BLUE)], foreground=[("selected", "#FFFFFF")])
    style.map("Treeview.Heading", background=[("active", Theme.PANEL_ALT)])
    style.configure("TPanedwindow", background=Theme.SHELL, sashwidth=5)
    style.configure("TSeparator", background=Theme.BORDER)
    return style


def style_axes(axis) -> None:
    axis.set_facecolor(Theme.PLOT_BG)
    axis.tick_params(colors=Theme.PLOT_TEXT, labelsize=8)
    axis.xaxis.label.set_color(Theme.PLOT_TEXT)
    axis.yaxis.label.set_color(Theme.PLOT_TEXT)
    axis.title.set_color(Theme.PLOT_TEXT)
    for spine in axis.spines.values():
        spine.set_color("#657180")
