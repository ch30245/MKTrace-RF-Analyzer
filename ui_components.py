from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from matplotlib.backends.backend_tkagg import NavigationToolbar2Tk

from theme import Theme


class SectionFrame(ttk.Frame):
    def __init__(self, master, title: str, **kwargs) -> None:
        super().__init__(master, style="Section.TFrame", padding=10, **kwargs)
        ttk.Label(self, text=title.upper(), style="SectionTitle.TLabel").grid(row=0, column=0, sticky="w", columnspan=20, pady=(0, 8))
        self.body = ttk.Frame(self, style="Panel.TFrame")
        self.body.grid(row=1, column=0, sticky="nsew")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        self.grid_propagate(False)


class ConnectionIndicator(ttk.Frame):
    def __init__(self, master) -> None:
        super().__init__(master, style="Shell.TFrame")
        self.canvas = tk.Canvas(self, width=12, height=12, highlightthickness=0, background=Theme.SHELL)
        self.canvas.pack(side="left", padx=(0, 6))
        self.dot = self.canvas.create_oval(2, 2, 10, 10, fill=Theme.DIM, outline="")
        self.label = ttk.Label(self, text="Disconnected", style="AppSubTitle.TLabel")
        self.label.pack(side="left")

    def set_state(self, state: str) -> None:
        states = {
            "connected": (Theme.GREEN, "Connected"),
            "searching": (Theme.AMBER, "Searching"),
            "error": (Theme.RED, "Connection Error"),
            "disconnected": (Theme.DIM, "Disconnected"),
        }
        color, text = states.get(state, states["disconnected"])
        self.canvas.itemconfigure(self.dot, fill=color)
        self.label.configure(text=text)


class MKTraceToolbar(NavigationToolbar2Tk):
    """Restyles the native Matplotlib toolbar without removing any tools."""

    def __init__(self, canvas, window, *, on_layout_changed=None) -> None:
        self._on_layout_changed = on_layout_changed
        self._subplot_observer_tool = None
        self._syncing_subplot_controls = False
        super().__init__(canvas, window, pack_toolbar=False)
        self.configure(background=Theme.PANEL_ALT, relief="flat", borderwidth=0)
        self._apply_widget_style(self)
        for child in self.winfo_children():
            if hasattr(child, "_image_file"):
                self._set_image_for_button(child)

    def _apply_widget_style(self, widget) -> None:
        for child in widget.winfo_children():
            try:
                child.configure(background=Theme.PANEL_ALT, foreground=Theme.TEXT, activebackground=Theme.BORDER, activeforeground=Theme.TEXT, relief="flat", borderwidth=0, highlightthickness=0)
            except tk.TclError:
                try:
                    child.configure(background=Theme.PANEL_ALT)
                except tk.TclError:
                    pass
            self._apply_widget_style(child)

    def configure_subplots(self, *args):
        subplotpars = self.canvas.figure.subplotpars
        geometry = {
            name: float(getattr(subplotpars, name))
            for name in ("left", "right", "bottom", "top", "wspace", "hspace")
        }
        tool = super().configure_subplots(*args)
        if self._on_layout_changed is not None and self._subplot_observer_tool is not tool:
            try:
                sliders = tuple(getattr(tool, "_sliders", ()))
            except TypeError:
                sliders = ()
            compatible = (
                len(sliders) == 6
                and all(
                    callable(getattr(slider, "on_changed", None))
                    and callable(getattr(slider, "set_val", None))
                    for slider in sliders
                )
            )
            if not compatible:
                self.canvas.figure.subplots_adjust(**geometry)
                self.canvas.draw_idle()
                messagebox.showerror(
                    "Plot layout",
                    "This Matplotlib version does not expose compatible Subplot controls; layout was not changed.",
                    parent=self.winfo_toplevel(),
                )
                return tool
            for slider in sliders:
                slider.on_changed(self._subplot_slider_changed)
            self._subplot_observer_tool = tool
        return tool

    def _subplot_slider_changed(self, _value) -> None:
        if self._syncing_subplot_controls or self._on_layout_changed is None:
            return
        subplotpars = self.canvas.figure.subplotpars
        values = {
            name: float(getattr(subplotpars, name))
            for name in ("left", "right", "bottom", "top", "wspace", "hspace")
        }
        self._on_layout_changed(values)

    def sync_subplot_controls(self, values: dict[str, float]) -> None:
        tool = self._subplot_observer_tool
        if tool is None:
            return
        try:
            sliders = tuple(getattr(tool, "_sliders", ()))
        except TypeError:
            return
        if len(sliders) != 6 or not all(callable(getattr(slider, "set_val", None)) for slider in sliders):
            return
        self._syncing_subplot_controls = True
        try:
            for name, slider in zip(("left", "bottom", "right", "top", "wspace", "hspace"), sliders):
                slider.set_val(values[name])
        finally:
            self._syncing_subplot_controls = False

    def save_figure(self, *args):
        supported = self.canvas.get_supported_filetypes()
        default_format = self.canvas.get_default_filetype()
        labels = {
            f"{description} (*.{extension})": extension
            for extension, description in supported.items()
        }
        selected_type = tk.StringVar(
            master=self,
            value=next(
                (label for label, extension in labels.items() if extension == default_format),
                next(iter(labels), ""),
            ),
        )
        filename = filedialog.asksaveasfilename(
            parent=self.winfo_toplevel(),
            title="Save the figure",
            filetypes=[(label, f"*.{extension}") for label, extension in labels.items()],
            defaultextension=f".{default_format}",
            initialfile=self.canvas.get_default_filename(),
            typevariable=selected_type,
        )
        return self.export_figure(filename, selected_type=labels.get(selected_type.get()))

    def export_figure(self, filename, *, selected_type: str | None = None) -> Path | None:
        if not filename:
            return None
        path = Path(filename).expanduser()
        supported = self.canvas.get_supported_filetypes()
        suffix = path.suffix.lower().lstrip(".")
        output_format = suffix if suffix else selected_type
        if output_format not in supported:
            messagebox.showerror(
                "Save figure",
                f"Choose a supported image type: {', '.join(sorted(supported))}.",
                parent=self.winfo_toplevel(),
            )
            return None
        if not path.suffix:
            path = path.with_suffix(f".{output_format}")
        try:
            self.canvas.figure.savefig(path, format=output_format)
        except Exception as exc:
            messagebox.showerror(
                "Save figure",
                f"Could not save {path}: {exc}",
                parent=self.winfo_toplevel(),
            )
            return None
        return path


def compact_idn(idn: str) -> tuple[str, str]:
    parts = [part.strip() for part in idn.split(",")]
    vendor_raw = parts[0] if parts else "Network Analyzer"
    upper = vendor_raw.upper()
    vendor = "Keysight" if "KEYSIGHT" in upper or "AGILENT" in upper else ("Rohde & Schwarz" if "ROHDE" in upper or "R&S" in upper else vendor_raw)
    model = parts[1] if len(parts) > 1 else "Network Analyzer"
    serial = parts[2] if len(parts) > 2 else ""
    return f"{vendor} {model}".strip(), serial
