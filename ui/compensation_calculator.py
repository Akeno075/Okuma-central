"""Calculadora dimensional en vivo para apoyo al ajuste de mecanizado.

El módulo calcula diferencias objetivo-medición y, de forma opcional, evalúa
una tolerancia proporcionada por el usuario. No se comunica con el CNC y no
traduce el resultado a un signo de offset. La gráfica anima la posición relativa
de la medición respecto al objetivo; no representa movimiento físico del CNC.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
import tkinter as tk
from tkinter import ttk


class CompensationInputError(ValueError):
    """Entrada numérica inválida para el cálculo."""


def parse_measurement(value: str, field_name: str) -> Decimal:
    text = str(value).strip().replace(",", ".")
    if not text:
        raise CompensationInputError(f"Captura {field_name}.")
    if len(text) > 64:
        raise CompensationInputError(f"El valor de {field_name} es demasiado largo.")
    try:
        number = Decimal(text)
    except InvalidOperation as exc:
        raise CompensationInputError(f"El valor de {field_name} no es numérico.") from exc
    if not number.is_finite():
        raise CompensationInputError(f"El valor de {field_name} debe ser finito.")
    if number != 0 and not -50 <= number.adjusted() <= 50:
        raise CompensationInputError(f"El valor de {field_name} está fuera del formato admitido.")
    return number


def calculate_difference(target: str, measured: str, axis: str) -> Decimal:
    """Calcula objetivo - medición; no determina el signo del offset CNC."""
    return parse_measurement(target, f"objetivo {axis}") - parse_measurement(measured, f"medición {axis}")


def evaluate_tolerance(difference: Decimal, tolerance_text: str, axis: str) -> bool | None:
    """Devuelve True/False; None cuando el usuario no indicó tolerancia."""
    if not str(tolerance_text).strip():
        return None
    tolerance = parse_measurement(tolerance_text, f"tolerancia de {axis}")
    if tolerance < 0:
        raise CompensationInputError(f"La tolerancia de {axis} no puede ser negativa.")
    return abs(difference) <= tolerance


def format_decimal(value: Decimal) -> str:
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered if rendered not in {"", "-0"} else "0"


class CompensationCalculator(ttk.Frame):
    """Panel visual con cálculo automático al modificar cualquier entrada."""

    C = {
        "navy": "#142B45", "navy2": "#1E4268", "blue": "#1677C8",
        "cyan": "#20A4C7", "text": "#182536", "muted": "#65758B",
        "white": "#FFFFFF", "bg": "#F3F6FA", "border": "#DCE5EF",
        "green": "#16794B", "green_bg": "#E8F6EE", "red": "#B42318",
        "red_bg": "#FDEDEC", "amber": "#946200", "amber_bg": "#FFF5D9",
        "neutral_bg": "#EEF3F8",
    }

    def __init__(self, master: tk.Misc):
        super().__init__(master, style="Page.TFrame")
        self.x_target_var = tk.StringVar()
        self.x_measured_var = tk.StringVar()
        self.x_tolerance_var = tk.StringVar()
        self.z_target_var = tk.StringVar()
        self.z_measured_var = tk.StringVar()
        self.z_tolerance_var = tk.StringVar()
        self.delta_x_var = tk.StringVar(value="—")
        self.delta_z_var = tk.StringVar(value="—")
        self.x_direction_var = tk.StringVar(value="Esperando valores de entrada")
        self.z_direction_var = tk.StringVar(value="Esperando valores de entrada")
        self.x_tolerance_status_var = tk.StringVar(value="Tolerancia no indicada")
        self.z_tolerance_status_var = tk.StringVar(value="Tolerancia no indicada")
        self.status_var = tk.StringVar(value="Captura objetivo y medición. Los resultados se actualizan automáticamente.")
        self._result_badges: dict[str, tk.Label] = {}
        self._graph_values: dict[str, Decimal | None] = {"X": None, "Z": None}
        self._graph_scales: dict[str, Decimal] = {"X": Decimal("0.01"), "Z": Decimal("0.01")}
        self._graph_current_ratio: dict[str, float] = {"X": 0.0, "Z": 0.0}
        self._graph_target_ratio: dict[str, float] = {"X": 0.0, "Z": 0.0}
        self._graph_animation_job: str | None = None
        self._build()
        for variable in (
            self.x_target_var, self.x_measured_var, self.x_tolerance_var,
            self.z_target_var, self.z_measured_var, self.z_tolerance_var,
        ):
            variable.trace_add("write", self._on_input_change)

    def _build(self) -> None:
        c = self.C
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        scroll_host = tk.Frame(self, bg=c["bg"])
        scroll_host.grid(row=0, column=0, sticky="nsew")
        scroll_host.columnconfigure(0, weight=1)
        scroll_host.rowconfigure(0, weight=1)
        self.page_canvas = tk.Canvas(scroll_host, bg=c["bg"], highlightthickness=0, borderwidth=0)
        self.page_scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.page_canvas.yview)
        self.page_canvas.configure(yscrollcommand=self.page_scrollbar.set)
        self.page_canvas.grid(row=0, column=0, sticky="nsew")
        self.page_scrollbar.grid(row=0, column=1, sticky="ns")
        self.body = tk.Frame(self.page_canvas, bg=c["bg"])
        self.body_window = self.page_canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._update_scroll_region)
        self.page_canvas.bind("<Configure>", self._resize_scroll_body)
        self.page_canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.body.bind("<MouseWheel>", self._on_mousewheel)
        self.body.columnconfigure(0, weight=1)

        header = tk.Frame(self.body, bg=c["bg"])
        header.grid(row=0, column=0, sticky="ew", pady=(2, 15))
        header.columnconfigure(0, weight=1)
        tk.Label(header, text="Compensaciones", bg=c["bg"], fg=c["navy"], font=("Segoe UI", 21, "bold")).grid(row=0, column=0, sticky="w")
        tk.Label(header, text="Calculadora dimensional · resultados en tiempo real", bg=c["bg"], fg=c["muted"], font=("Segoe UI", 10)).grid(row=1, column=0, sticky="w", pady=(3, 0))
        live = tk.Label(header, text="●  CÁLCULO EN VIVO", bg=c["green_bg"], fg=c["green"], padx=12, pady=7, font=("Segoe UI", 9, "bold"))
        live.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))

        input_card = tk.Frame(self.body, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=18, pady=16)
        input_card.grid(row=1, column=0, sticky="ew", pady=(0, 13))
        input_card.columnconfigure(0, weight=1)
        input_card.columnconfigure(1, weight=1)
        self._axis_inputs(input_card, "X", "Diámetro · Ø", 0,
                          self.x_target_var, self.x_measured_var, self.x_tolerance_var)
        self._axis_inputs(input_card, "Z", "Longitud axial", 1,
                          self.z_target_var, self.z_measured_var, self.z_tolerance_var)
        tk.Label(input_card, text="Usa la misma unidad en objetivo, medición y tolerancia. La tolerancia es opcional.",
                 bg=c["white"], fg=c["muted"], font=("Segoe UI", 9)).grid(row=2, column=0, columnspan=2, sticky="w", pady=(13, 0))

        result_area = tk.Frame(self.body, bg=c["bg"])
        result_area.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        result_area.columnconfigure(0, weight=1)
        result_area.columnconfigure(1, weight=1)
        self._result_card(result_area, "EJE X · DIFERENCIA DIAMETRAL", "X", 0)
        self._result_card(result_area, "EJE Z · DIFERENCIA AXIAL", "Z", 1)

        graph_card = tk.Frame(self.body, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=16, pady=12)
        graph_card.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        graph_card.columnconfigure(0, weight=1)
        graph_header = tk.Frame(graph_card, bg=c["white"])
        graph_header.grid(row=0, column=0, sticky="ew")
        graph_header.columnconfigure(0, weight=1)
        tk.Label(graph_header, text="VISUALIZACIÓN DE LA CORRECCIÓN", bg=c["white"], fg=c["navy"], font=("Segoe UI", 9, "bold")).grid(row=0, column=0, sticky="w")
        legend = tk.Frame(graph_header, bg=c["white"])
        legend.grid(row=0, column=1, sticky="e")
        tk.Label(legend, text="● OBJETIVO", bg=c["white"], fg=c["green"], font=("Segoe UI", 8, "bold")).pack(side="left", padx=(0, 10))
        tk.Label(legend, text="● MEDICIÓN", bg=c["white"], fg=c["blue"], font=("Segoe UI", 8, "bold")).pack(side="left")
        self.graph_canvas = tk.Canvas(graph_card, height=166, bg=c["white"], highlightthickness=0, borderwidth=0)
        self.graph_canvas.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.graph_canvas.bind("<Configure>", lambda _event: self._draw_graph())
        tk.Label(
            graph_card,
            text="La medición se representa respecto al objetivo. La flecha indica la diferencia calculada, no un movimiento real ni una orden de offset al CNC.",
            bg=c["white"], fg=c["muted"], font=("Segoe UI", 8), anchor="w", justify="left", wraplength=1100,
        ).grid(row=2, column=0, sticky="ew", pady=(4, 0))

        status = tk.Frame(self.body, bg=c["neutral_bg"], padx=14, pady=11)
        status.grid(row=4, column=0, sticky="ew", pady=(0, 12))
        tk.Label(status, text="ESTADO DEL CÁLCULO", bg=c["neutral_bg"], fg=c["navy"], font=("Segoe UI", 8, "bold")).pack(anchor="w")
        tk.Label(status, textvariable=self.status_var, bg=c["neutral_bg"], fg=c["text"], font=("Segoe UI", 9), anchor="w", justify="left", wraplength=1050).pack(anchor="w", pady=(3, 0))

        warning = tk.Frame(self.body, bg=c["amber_bg"], padx=14, pady=12)
        warning.grid(row=5, column=0, sticky="ew")
        tk.Label(warning, text="IMPORTANTE", bg=c["amber_bg"], fg=c["amber"], font=("Segoe UI", 9, "bold")).pack(anchor="w")
        tk.Label(warning,
                 text=("El cálculo es informativo: diferencia = objetivo − medición. En X se conserva el valor diametral; "
                       "no se divide entre dos. Un resultado positivo indica que la medición está por debajo del objetivo; "
                       "uno negativo indica que está por encima. Esto NO determina el signo ni el valor de un offset del CNC. "
                       "No se envían cambios al torno. Cualquier ajuste debe validarse con el plano, la convención del control "
                       "y la autorización del responsable del proceso."),
                 bg=c["amber_bg"], fg=c["amber"], font=("Segoe UI", 9), justify="left", anchor="w", wraplength=1100).pack(anchor="w", fill="x", pady=(3, 0))

        actions = tk.Frame(self.body, bg=c["bg"])
        actions.grid(row=6, column=0, sticky="e", pady=(12, 0))
        ttk.Button(actions, text="Limpiar datos", command=self.clear, style="Secondary.TButton").pack(side="right")

    def _update_scroll_region(self, _event=None):
        self.page_canvas.configure(scrollregion=self.page_canvas.bbox("all"))

    def _resize_scroll_body(self, event):
        self.page_canvas.itemconfigure(self.body_window, width=event.width)

    def _on_mousewheel(self, event):
        if event.delta:
            self.page_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _axis_inputs(self, parent, axis, subtitle, column, target_var, measured_var, tolerance_var):
        c = self.C
        panel = tk.Frame(parent, bg=c["white"])
        panel.grid(row=0, column=column, sticky="nsew", padx=(0, 10) if column == 0 else (10, 0))
        tk.Label(panel, text=f"EJE {axis}", bg=c["white"], fg=c["blue"], font=("Segoe UI", 10, "bold")).grid(row=0, column=0, sticky="w")
        tk.Label(panel, text=subtitle, bg=c["white"], fg=c["muted"], font=("Segoe UI", 9)).grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Separator(panel, orient="horizontal").grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 10))
        rows = (("Objetivo", target_var, "Valor nominal"), ("Medición", measured_var, "Valor medido"), ("Tolerancia ±", tolerance_var, "Opcional"))
        for index, (label, variable, hint) in enumerate(rows, start=2):
            tk.Label(panel, text=label, bg=c["white"], fg=c["text"], font=("Segoe UI", 9, "bold" if index < 4 else "normal")).grid(row=index, column=0, sticky="w", pady=4)
            entry = ttk.Entry(panel, textvariable=variable, width=18, style="Input.TEntry")
            entry.grid(row=index, column=1, sticky="ew", padx=(12, 8), pady=4)
            tk.Label(panel, text=hint, bg=c["white"], fg=c["muted"], font=("Segoe UI", 8)).grid(row=index, column=2, sticky="w")
        panel.columnconfigure(1, weight=1)

    def _result_card(self, parent, title, axis, column):
        c = self.C
        card = tk.Frame(parent, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=17, pady=15)
        card.grid(row=0, column=column, sticky="nsew", padx=(0, 6) if column == 0 else (6, 0))
        tk.Label(card, text=title, bg=c["white"], fg=c["muted"], font=("Segoe UI", 8, "bold")).pack(anchor="w")
        value_var = self.delta_x_var if axis == "X" else self.delta_z_var
        direction_var = self.x_direction_var if axis == "X" else self.z_direction_var
        tolerance_var = self.x_tolerance_status_var if axis == "X" else self.z_tolerance_status_var
        tk.Label(card, textvariable=value_var, bg=c["white"], fg=c["navy"], font=("Segoe UI", 27, "bold")).pack(anchor="w", pady=(5, 0))
        tk.Label(card, textvariable=direction_var, bg=c["white"], fg=c["text"], font=("Segoe UI", 9)).pack(anchor="w", pady=(3, 8))
        badge = tk.Label(card, textvariable=tolerance_var, bg=c["neutral_bg"], fg=c["muted"], padx=9, pady=5, font=("Segoe UI", 8, "bold"))
        badge.pack(anchor="w")
        self._result_badges[axis] = badge

    def _on_input_change(self, *_args):
        computed: list[str] = []
        issues: list[str] = []
        axes = (
            ("X", self.x_target_var.get(), self.x_measured_var.get(), self.x_tolerance_var.get(), self.delta_x_var, self.x_direction_var, self.x_tolerance_status_var),
            ("Z", self.z_target_var.get(), self.z_measured_var.get(), self.z_tolerance_var.get(), self.delta_z_var, self.z_direction_var, self.z_tolerance_status_var),
        )
        for axis, target, measured, tolerance, output, direction, tolerance_status in axes:
            try:
                if not target.strip() and not measured.strip():
                    output.set("—")
                    direction.set("Esperando valores de entrada")
                    tolerance_status.set("Tolerancia no indicada")
                    self._set_badge(axis, "neutral")
                    self._set_graph_value(axis, None)
                    continue
                if not target.strip() or not measured.strip():
                    output.set("—")
                    direction.set("Completa objetivo y medición")
                    tolerance_status.set("Pendiente de cálculo")
                    self._set_badge(axis, "neutral")
                    self._set_graph_value(axis, None)
                    continue
                difference = calculate_difference(target, measured, axis)
                self._set_graph_value(axis, difference)
                output.set(format_decimal(difference))
                if difference > 0:
                    direction.set("La medición está por debajo del objetivo")
                elif difference < 0:
                    direction.set("La medición está por encima del objetivo")
                else:
                    direction.set("La medición coincide con el objetivo")
                result = evaluate_tolerance(difference, tolerance, axis)
                if result is None:
                    tolerance_status.set("Tolerancia no indicada")
                    self._set_badge(axis, "neutral")
                elif result:
                    tolerance_status.set("DENTRO DE TOLERANCIA")
                    self._set_badge(axis, "good")
                else:
                    tolerance_status.set("FUERA DE TOLERANCIA")
                    self._set_badge(axis, "bad")
                computed.append(axis)
            except CompensationInputError as exc:
                output.set("—")
                direction.set("Revisa los datos capturados")
                tolerance_status.set("Dato inválido")
                self._set_badge(axis, "bad")
                self._set_graph_value(axis, None)
                issues.append(f"Eje {axis}: {exc}")

        if issues:
            self.status_var.set("  ·  ".join(issues))
        elif computed:
            self.status_var.set("Cálculo actualizado automáticamente para: " + " y ".join(computed) + ". Ningún valor se envía al CNC.")
        else:
            self.status_var.set("Captura objetivo y medición. Los resultados se actualizan automáticamente.")

    def _set_badge(self, axis: str, state: str):
        c = self.C
        colors = {
            "neutral": (c["neutral_bg"], c["muted"]),
            "good": (c["green_bg"], c["green"]),
            "bad": (c["red_bg"], c["red"]),
        }
        if axis in self._result_badges:
            bg, fg = colors[state]
            self._result_badges[axis].configure(bg=bg, fg=fg)

    def _set_graph_value(self, axis: str, difference: Decimal | None) -> None:
        """Actualiza el objetivo gráfico y anima el indicador hasta la nueva posición."""
        self._graph_values[axis] = difference
        if difference is None:
            self._graph_target_ratio[axis] = 0.0
        else:
            magnitude = abs(difference)
            # La escala se amplía cuando aparece una desviación mayor y se
            # conserva durante la sesión para que las variaciones sean visibles.
            if magnitude > self._graph_scales[axis] * Decimal("0.38"):
                self._graph_scales[axis] = magnitude / Decimal("0.38")
            ratio = float(difference / self._graph_scales[axis])
            self._graph_target_ratio[axis] = max(-0.42, min(0.42, -ratio * 0.38))
        if self._graph_animation_job is None:
            self._animate_graph()
        self._draw_graph()

    def _animate_graph(self) -> None:
        """Mueve suavemente los marcadores en pantalla al capturar nuevos valores."""
        moving = False
        for axis in ("X", "Z"):
            current = self._graph_current_ratio[axis]
            target = self._graph_target_ratio[axis]
            remaining = target - current
            if abs(remaining) <= 0.003:
                self._graph_current_ratio[axis] = target
            else:
                self._graph_current_ratio[axis] = current + remaining * 0.34
                moving = True
        self._draw_graph()
        if moving:
            self._graph_animation_job = self.after(16, self._animate_graph)
        else:
            self._graph_animation_job = None

    def _draw_graph(self) -> None:
        """Dibuja las diferencias como posiciones relativas de medición y objetivo."""
        canvas = getattr(self, "graph_canvas", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("all")
        width = max(canvas.winfo_width(), 520)
        height = max(canvas.winfo_height(), 166)
        left, right = 175, width - 35
        center = (left + right) / 2
        half_span = max(45, (right - left) * 0.42)
        rows = (("X", 47, "X · DIÁMETRO"), ("Z", 119, "Z · AXIAL"))
        for axis, y, label in rows:
            difference = self._graph_values[axis]
            canvas.create_text(8, y - 4, text=label, anchor="w", fill=self.C["navy"], font=("Segoe UI", 9, "bold"))
            canvas.create_line(left, y, right, y, fill=self.C["border"], width=3)
            canvas.create_line(center, y - 15, center, y + 15, fill=self.C["green"], width=2)
            canvas.create_text(center, y + 24, text="OBJETIVO", fill=self.C["green"], font=("Segoe UI", 7, "bold"))
            if difference is None:
                canvas.create_text(right, y - 14, text="Completa objetivo y medición", anchor="e", fill=self.C["muted"], font=("Segoe UI", 8))
                continue
            marker_x = center + self._graph_current_ratio[axis] * half_span
            canvas.create_line(marker_x, y, center, y, fill=self.C["blue"], width=3, arrow="last", arrowshape=(9, 11, 4))
            radius = 7
            canvas.create_oval(marker_x-radius, y-radius, marker_x+radius, y+radius, fill=self.C["blue"], outline=self.C["white"], width=2)
            sign = "+" if difference > 0 else ""
            delta_text = f"Δ{axis} = {sign}{format_decimal(difference)}"
            canvas.create_text(right, y - 15, text=delta_text, anchor="e", fill=self.C["blue"], font=("Segoe UI", 9, "bold"))
            scale_label = format_decimal(self._graph_scales[axis].quantize(Decimal("0.0001")))
            canvas.create_text(left, y + 24, text=f"Escala relativa ±{scale_label}", anchor="w", fill=self.C["muted"], font=("Segoe UI", 7))
            canvas.create_text(marker_x, y - 15, text="MEDICIÓN", anchor="center", fill=self.C["blue"], font=("Segoe UI", 7, "bold"))

    def clear(self):
        for variable in (
            self.x_target_var, self.x_measured_var, self.x_tolerance_var,
            self.z_target_var, self.z_measured_var, self.z_tolerance_var,
        ):
            variable.set("")
        self._graph_scales = {"X": Decimal("0.01"), "Z": Decimal("0.01")}
        # Las trazas actualizan automáticamente las tarjetas y el estado.
