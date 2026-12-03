"""Interfaz principal de OKUMA CENTRAL MONITOR V1.4."""
from __future__ import annotations

import csv
import queue
import threading
import tkinter as tk
from datetime import datetime
from tkinter import ttk, messagebox, filedialog
from typing import Any, Callable

from mtconnect.discovery import discover_agents
from mtconnect.client import current, probe
from mtconnect.parser import make_summary
from thinc.http_client import ThincBridgeClient, ThincBridgeError


APP_TITLE = "OKUMA CENTRAL MONITOR"
APP_VERSION = "V1.4.2 · THINC BRIDGE V3.2 · ESCRITURA VERIFICADA"

COLORS = {
    "navy": "#14233B",
    "navy_2": "#1E3556",
    "blue": "#2563EB",
    "bg": "#F1F5F9",
    "white": "#FFFFFF",
    "text": "#172033",
    "muted": "#64748B",
    "border": "#DCE3ED",
    "green": "#16834A",
    "green_bg": "#E8F7EF",
    "red": "#B42318",
    "red_bg": "#FEECEB",
    "amber": "#946200",
    "amber_bg": "#FFF5D9",
    "gray_bg": "#EEF2F6",
}

SUMMARY_FIELDS = [
    "Disponibilidad",
    "Paro de emergencia",
    "Modo de operación",
    "Modo CNC",
    "Programa CNC",
    "Ejecución",
    "Piezas producidas",
    "Velocidad husillo 1",
    "Carga husillo 1",
    "Posición eje X",
    "Posición eje Z",
]

CONDITION_TAGS = {"normal", "warning", "fault", "unavailable"}


def extract_condition_summary(observations: list[dict[str, Any]]) -> dict[str, Any]:
    """Resume CONDITIONS sin inferir que no existen alarmas cuando no se publican."""
    conditions = [
        item for item in observations
        if str(item.get("category", "")).upper() == "CONDITION"
        or str(item.get("xml_tag", "")).lower() in CONDITION_TAGS
    ]

    if not conditions:
        return {
            "status": "SIN DATOS",
            "severity": "unknown",
            "count": 0,
            "detail": (
                "El Agent no entregó observaciones CONDITION en esta lectura. "
                "Esto no confirma que la máquina esté libre de alarmas."
            ),
        }

    severity_rank = {"fault": 3, "warning": 2, "unavailable": 1, "normal": 0}
    labels = {
        "fault": "FALLA",
        "warning": "ADVERTENCIA",
        "unavailable": "NO DISPONIBLE",
        "normal": "NORMAL",
    }
    severity = "normal"
    lines: list[str] = []

    for item in conditions:
        tag = str(item.get("xml_tag", "")).lower()
        if tag not in CONDITION_TAGS:
            tag = "unavailable"
        if severity_rank[tag] > severity_rank[severity]:
            severity = tag

        name = str(item.get("name") or item.get("id") or "Condición")
        code = ""
        message = ""
        details = str(item.get("details") or "")
        for part in details.split(";"):
            key, sep, value = part.strip().partition("=")
            if not sep:
                continue
            if key.lower() in {"code", "nativecode"} and value:
                code = value
            elif key.lower() == "message" and value:
                message = value
        line = f"{name}: {labels[tag]}"
        if code:
            line += f" · Código {code}"
        if message:
            line += f"\n{message}"
        elif item.get("value") and str(item.get("value")) != "(sin valor textual)":
            line += f"\n{item.get('value')}"
        lines.append(line)

    max_visible = 4
    detail = "\n\n".join(lines[:max_visible])
    if len(lines) > max_visible:
        detail += f"\n\n… y {len(lines) - max_visible} condición(es) más."

    return {
        "status": labels[severity],
        "severity": severity,
        "count": len(conditions),
        "detail": detail,
    }


class MainWindow:
    REFRESH_INTERVAL_MS = 30_000
    DISCOVERY_INTERVAL_MS = 300_000
    BRIDGE_PORT_DEFAULT = "5010"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_TITLE} {APP_VERSION}")
        self.root.minsize(900, 620)
        self.root.configure(bg=COLORS["bg"])
        self._start_maximized()

        self.events: queue.Queue = queue.Queue()
        self.machines: list[dict[str, Any]] = []
        self.machine_widgets: dict[str, dict[str, Any]] = {}
        self.machine_cards: list[tk.Widget] = []
        self.current_cache: dict[str, dict[str, Any]] = {}

        self.scanning = False
        self.refreshing = False
        self.bridge_busy = False
        self.closed = False
        self._layout_after_id: str | None = None
        self._fullscreen = False

        self.network_var = tk.StringVar(value="192.168.214.0/24")
        self.status_var = tk.StringVar(value="Iniciando aplicación...")
        self.count_var = tk.StringVar(value="0 tornos detectados")

        self.bridge_ip_var = tk.StringVar()
        self.bridge_port_var = tk.StringVar(value=self.BRIDGE_PORT_DEFAULT)
        self.bridge_status_var = tk.StringVar(value="NO COMPROBADO")
        self.bridge_info_var = tk.StringVar(value="Conecta con el ThincBridge del CNC seleccionado.")
        self.variable_index_var = tk.StringVar(value="5")
        self.variable_new_value_var = tk.StringVar()
        self.variable_current_value_var = tk.StringVar(value="—")
        self.variable_source_var = tk.StringVar(value="Todavía no se consulta una variable.")
        self.variable_original_value: float | None = None
        self.variable_original_index: int | None = None
        self.variable_last_value: float | None = None
        self.variable_last_index: int | None = None
        self.bridge_write_enabled = False
        self.bridge_variable_count = 0
        self.published_cache: dict[int, float] = {}

        self._configure_styles()
        self._build_interface()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<F11>", self._toggle_fullscreen)
        self.root.bind("<Escape>", self._exit_fullscreen)
        self.root.bind("<Configure>", self._on_root_resize, add="+")
        self.root.after(150, self._process_events)
        self.root.after(500, self.start_discovery)
        self.root.after(self.REFRESH_INTERVAL_MS, self.periodic_refresh)
        self.root.after(self.DISCOVERY_INTERVAL_MS, self.periodic_discovery)

    # ------------------------------------------------------------------
    # Ventana y estilos adaptables
    # ------------------------------------------------------------------
    def _start_maximized(self) -> None:
        try:
            self.root.state("zoomed")
        except tk.TclError:
            try:
                width = self.root.winfo_screenwidth()
                height = self.root.winfo_screenheight()
                self.root.geometry(f"{width}x{height}+0+0")
            except tk.TclError:
                self.root.geometry("1200x800")

    def _toggle_fullscreen(self, _event=None):
        self._fullscreen = not self._fullscreen
        self.root.attributes("-fullscreen", self._fullscreen)
        return "break"

    def _exit_fullscreen(self, _event=None):
        if self._fullscreen:
            self._fullscreen = False
            self.root.attributes("-fullscreen", False)
            self._start_maximized()
        return "break"

    def _on_root_resize(self, event):
        if event.widget is not self.root or not hasattr(self, "cards_frame"):
            return
        if self._layout_after_id:
            try:
                self.root.after_cancel(self._layout_after_id)
            except tk.TclError:
                pass
        self._layout_after_id = self.root.after(140, self._layout_cards)

    def _configure_styles(self):
        self.root.configure(bg=COLORS["bg"])
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=COLORS["bg"])
        style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["text"], font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI", 19, "bold"), foreground=COLORS["navy"])
        style.configure("Subtitle.TLabel", font=("Segoe UI", 9), foreground=COLORS["muted"])
        style.configure("TButton", font=("Segoe UI", 9, "bold"), padding=(10, 7))
        style.configure("TNotebook.Tab", padding=(13, 8), font=("Segoe UI", 9, "bold"))
        style.configure("Treeview", rowheight=25, font=("Segoe UI", 9), background=COLORS["white"], fieldbackground=COLORS["white"])
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"), background="#E9EEF5", foreground=COLORS["navy"])
        style.configure("Card.TLabelframe", background=COLORS["white"], bordercolor=COLORS["border"], relief="solid")
        style.configure("Card.TLabelframe.Label", background=COLORS["white"], foreground=COLORS["navy"], font=("Segoe UI", 10, "bold"))

    # ------------------------------------------------------------------
    # Construcción de interfaz
    # ------------------------------------------------------------------
    def _build_interface(self):
        header = tk.Frame(self.root, bg=COLORS["navy"], height=72)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, text=APP_TITLE, bg=COLORS["navy"], fg=COLORS["white"], font=("Segoe UI", 18, "bold")).pack(anchor="w", padx=22, pady=(10, 0))
        tk.Label(header, text="Monitoreo MTConnect · Variables comunes mediante ThincBridge", bg=COLORS["navy"], fg="#C8D5E5", font=("Segoe UI", 9)).pack(anchor="w", padx=23, pady=(1, 0))

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=14, pady=10)

        self.monitor_tab = ttk.Frame(self.notebook, padding=12)
        self.variables_tab = ttk.Frame(self.notebook, padding=12)
        self.programs_tab = ttk.Frame(self.notebook, padding=18)
        self.compensations_tab = ttk.Frame(self.notebook, padding=18)
        self.history_tab = ttk.Frame(self.notebook, padding=18)

        self.notebook.add(self.monitor_tab, text="Monitoreo")
        self.notebook.add(self.variables_tab, text="Variables comunes")
        self.notebook.add(self.programs_tab, text="Programas CNC")
        self.notebook.add(self.compensations_tab, text="Compensaciones")
        self.notebook.add(self.history_tab, text="Historial")

        self._build_monitoring()
        self._build_variables_tab()
        self._build_placeholder(self.programs_tab, "Administrador de programas CNC", "Módulo pendiente de integración. Esta versión no transfiere ni ejecuta programas en el control.")
        self._build_placeholder(self.compensations_tab, "Compensaciones", "Módulo pendiente. No se modifican offsets ni compensaciones desde esta versión.")
        self._build_placeholder(self.history_tab, "Historial de operaciones", "Aquí se integrará el historial de consultas y modificaciones confirmadas.")

        footer = tk.Frame(self.root, bg=COLORS["bg"], padx=16, pady=5)
        footer.pack(fill="x")
        tk.Label(footer, textvariable=self.status_var, bg=COLORS["bg"], fg=COLORS["muted"], font=("Segoe UI", 8), anchor="w").pack(side="left", fill="x", expand=True)
        tk.Label(footer, text="F11: pantalla completa · Esc: volver", bg=COLORS["bg"], fg=COLORS["muted"], font=("Segoe UI", 8)).pack(side="right")

    def _build_monitoring(self):
        toolbar = tk.Frame(self.monitor_tab, bg=COLORS["bg"])
        toolbar.pack(fill="x", pady=(0, 8))
        tk.Label(toolbar, text="Red IPv4:", bg=COLORS["bg"], fg=COLORS["text"], font=("Segoe UI", 9, "bold")).pack(side="left")
        ttk.Entry(toolbar, textvariable=self.network_var, width=22).pack(side="left", padx=(7, 8))
        self.scan_button = ttk.Button(toolbar, text="Detectar tornos", command=self.start_discovery)
        self.scan_button.pack(side="left", padx=3)
        self.refresh_button = ttk.Button(toolbar, text="Actualizar datos", command=self.start_data_refresh)
        self.refresh_button.pack(side="left", padx=3)
        tk.Label(toolbar, textvariable=self.count_var, bg=COLORS["bg"], fg=COLORS["muted"], font=("Segoe UI", 9)).pack(side="right")

        # Contenedor desplazable: permite mostrar varios equipos en pantallas pequeñas.
        scroll_host = tk.Frame(self.monitor_tab, bg=COLORS["bg"])
        scroll_host.pack(fill="both", expand=True)
        self.cards_canvas = tk.Canvas(scroll_host, bg=COLORS["bg"], highlightthickness=0)
        scrollbar = ttk.Scrollbar(scroll_host, orient="vertical", command=self.cards_canvas.yview)
        self.cards_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.cards_canvas.pack(side="left", fill="both", expand=True)
        self.cards_frame = ttk.Frame(self.cards_canvas)
        self.cards_window = self.cards_canvas.create_window((0, 0), window=self.cards_frame, anchor="nw")
        self.cards_frame.bind("<Configure>", self._update_scroll_region)
        self.cards_canvas.bind("<Configure>", self._resize_cards_canvas)
        self._show_empty_message("Buscando dispositivos MTConnect...")

    def _build_variables_tab(self):
        intro = tk.LabelFrame(self.variables_tab, text="Conexión con ThincBridge", bg=COLORS["white"], fg=COLORS["navy"], padx=12, pady=10, font=("Segoe UI", 10, "bold"))
        intro.pack(fill="x", pady=(0, 10))
        tk.Label(intro, text="Conecta con ThincBridge V3.2 en el puerto 5010. La escritura solo se habilita cuando /health confirma write_enabled=true y read_only=false. El valor escrito permanece en el CNC; no se restaura automáticamente.", bg=COLORS["white"], fg=COLORS["muted"], wraplength=1100, justify="left", font=("Segoe UI", 9)).grid(row=0, column=0, columnspan=6, sticky="w", pady=(0, 8))

        tk.Label(intro, text="IP del CNC:", bg=COLORS["white"], fg=COLORS["text"]).grid(row=1, column=0, sticky="w")
        self.bridge_ip_entry = ttk.Entry(intro, textvariable=self.bridge_ip_var, width=19)
        self.bridge_ip_entry.grid(row=1, column=1, padx=(5, 14), sticky="w")
        tk.Label(intro, text="Puerto:", bg=COLORS["white"], fg=COLORS["text"]).grid(row=1, column=2, sticky="w")
        ttk.Entry(intro, textvariable=self.bridge_port_var, width=8).grid(row=1, column=3, padx=(5, 14), sticky="w")
        self.bridge_check_button = ttk.Button(intro, text="Comprobar puente", command=self.check_bridge)
        self.bridge_check_button.grid(row=1, column=4, padx=4)
        self.bridge_refresh_button = ttk.Button(intro, text="Actualizar rango publicado", command=self.refresh_published_variables)
        self.bridge_refresh_button.grid(row=1, column=5, padx=4)

        self.bridge_status_label = tk.Label(intro, textvariable=self.bridge_status_var, bg=COLORS["white"], fg=COLORS["amber"], font=("Segoe UI", 9, "bold"))
        self.bridge_status_label.grid(row=2, column=0, sticky="w", pady=(10, 0))
        tk.Label(intro, textvariable=self.bridge_info_var, bg=COLORS["white"], fg=COLORS["muted"], wraplength=1050, justify="left", font=("Segoe UI", 8)).grid(row=2, column=1, columnspan=5, sticky="w", pady=(10, 0))

        variable_card = tk.LabelFrame(self.variables_tab, text="Consulta y modificación de variable común", bg=COLORS["white"], fg=COLORS["navy"], padx=12, pady=10, font=("Segoe UI", 10, "bold"))
        variable_card.pack(fill="x", pady=(0, 10))
        tk.Label(variable_card, text="Índice (1–1000):", bg=COLORS["white"], fg=COLORS["text"]).grid(row=0, column=0, sticky="w")
        ttk.Entry(variable_card, textvariable=self.variable_index_var, width=12).grid(row=0, column=1, padx=(6, 15), sticky="w")
        tk.Label(variable_card, text="Valor actual:", bg=COLORS["white"], fg=COLORS["text"]).grid(row=0, column=2, sticky="w")
        tk.Label(variable_card, textvariable=self.variable_current_value_var, bg=COLORS["white"], fg=COLORS["navy"], font=("Segoe UI", 11, "bold")).grid(row=0, column=3, padx=(6, 18), sticky="w")
        self.read_variable_button = ttk.Button(variable_card, text="Consultar CV", command=self.read_selected_variable)
        self.read_variable_button.grid(row=0, column=4, padx=3)

        tk.Label(variable_card, text="Nuevo valor:", bg=COLORS["white"], fg=COLORS["text"]).grid(row=1, column=0, sticky="w", pady=(12, 0))
        ttk.Entry(variable_card, textvariable=self.variable_new_value_var, width=18).grid(row=1, column=1, padx=(6, 15), pady=(12, 0), sticky="w")
        self.write_variable_button = ttk.Button(variable_card, text="Modificar variable", command=self.write_selected_variable, state="disabled")
        self.write_variable_button.grid(row=1, column=2, padx=3, pady=(12, 0), sticky="w")
        self.restore_variable_button = ttk.Button(variable_card, text="Restaurar valor original", command=self.restore_selected_variable, state="disabled")
        self.restore_variable_button.grid(row=1, column=3, padx=3, pady=(12, 0), sticky="w")
        tk.Label(variable_card, textvariable=self.variable_source_var, bg=COLORS["white"], fg=COLORS["muted"], wraplength=1100, justify="left", font=("Segoe UI", 8)).grid(row=2, column=0, columnspan=6, sticky="w", pady=(12, 0))

        list_card = tk.LabelFrame(self.variables_tab, text="Variables devueltas por MTConnect", bg=COLORS["white"], fg=COLORS["navy"], padx=10, pady=8, font=("Segoe UI", 10, "bold"))
        list_card.pack(fill="both", expand=True)
        tk.Label(list_card, text="Esta tabla muestra únicamente el rango que MTConnect publica actualmente. La capacidad total reportada por THINC se muestra al comprobar el puente.", bg=COLORS["white"], fg=COLORS["muted"], justify="left", wraplength=1100, font=("Segoe UI", 8)).pack(anchor="w", pady=(0, 6))
        columns = ("index", "value")
        self.variables_table = ttk.Treeview(list_card, columns=columns, show="headings", height=8)
        self.variables_table.heading("index", text="Variable")
        self.variables_table.heading("value", text="Valor leído")
        self.variables_table.column("index", width=130, anchor="center")
        self.variables_table.column("value", width=220, anchor="e")
        table_scroll = ttk.Scrollbar(list_card, orient="vertical", command=self.variables_table.yview)
        self.variables_table.configure(yscrollcommand=table_scroll.set)
        table_scroll.pack(side="right", fill="y")
        self.variables_table.pack(side="left", fill="both", expand=True)

    def _build_placeholder(self, parent, title: str, description: str):
        tk.Label(parent, text=title, bg=COLORS["bg"], fg=COLORS["navy"], font=("Segoe UI", 18, "bold")).pack(anchor="w", pady=(14, 8))
        tk.Label(parent, text=description, bg=COLORS["bg"], fg=COLORS["muted"], font=("Segoe UI", 10), wraplength=1000, justify="left").pack(anchor="w")

    # ------------------------------------------------------------------
    # Monitoreo de equipos y condiciones
    # ------------------------------------------------------------------
    def _show_empty_message(self, message: str):
        for widget in self.cards_frame.winfo_children():
            widget.destroy()
        self.machine_widgets.clear()
        self.machine_cards.clear()
        tk.Label(self.cards_frame, text=message, bg=COLORS["bg"], fg=COLORS["muted"], font=("Segoe UI", 11)).grid(row=0, column=0, sticky="n", pady=45)

    def _update_scroll_region(self, _event=None):
        try:
            self.cards_canvas.configure(scrollregion=self.cards_canvas.bbox("all"))
        except tk.TclError:
            pass

    def _resize_cards_canvas(self, event):
        try:
            self.cards_canvas.itemconfigure(self.cards_window, width=event.width)
        except tk.TclError:
            pass
        self._layout_cards()

    def _layout_cards(self):
        self._layout_after_id = None
        if not self.machine_cards:
            return
        width = max(1, self.cards_canvas.winfo_width())
        if width < 760:
            columns = 1
        elif width >= 1600:
            columns = 3
        else:
            columns = 2
        for index, card in enumerate(self.machine_cards):
            card.grid(row=index // columns, column=index % columns, sticky="nsew", padx=6, pady=6)
        for column in range(3):
            self.cards_frame.columnconfigure(column, weight=1 if column < columns else 0)
        self._update_scroll_region()

    def start_discovery(self):
        if self.scanning or self.closed:
            return
        network = self.network_var.get().strip()
        self.scanning = True
        self.scan_button.configure(state="disabled")
        self.status_var.set("Buscando dispositivos MTConnect...")

        def worker():
            try:
                result = discover_agents(network)
                self.events.put(("discovery_done", result))
            except Exception as exc:
                self.events.put(("discovery_error", str(exc)))

        threading.Thread(target=worker, name="mtconnect-discovery", daemon=True).start()

    def _render_cards(self):
        for widget in self.cards_frame.winfo_children():
            widget.destroy()
        self.machine_widgets.clear()
        self.machine_cards.clear()
        self.count_var.set(f"{len(self.machines)} tornos detectados")

        if not self.machines:
            self._show_empty_message("No se encontraron tornos Okuma con MTConnect disponible.")
            return

        for machine in self.machines:
            card = tk.Frame(self.cards_frame, bg=COLORS["white"], highlightbackground=COLORS["border"], highlightthickness=1, padx=12, pady=10)
            self.machine_cards.append(card)
            card.columnconfigure(1, weight=1)

            tk.Label(card, text=machine.get("device_name") or "Dispositivo MTConnect", bg=COLORS["white"], fg=COLORS["navy"], font=("Segoe UI", 11, "bold")).grid(row=0, column=0, sticky="w")
            status = tk.Label(card, text="Esperando lectura...", bg=COLORS["white"], fg=COLORS["amber"], font=("Segoe UI", 8, "bold"))
            status.grid(row=0, column=1, sticky="e")
            tk.Label(card, text=f'{machine.get("ip")}:{machine.get("port")}', bg=COLORS["white"], fg=COLORS["muted"], font=("Segoe UI", 8)).grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 8))
            ttk.Separator(card).grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 7))

            value_labels: dict[str, tk.Label] = {}
            for row_index, field in enumerate(SUMMARY_FIELDS, start=3):
                tk.Label(card, text=field, bg=COLORS["white"], fg=COLORS["muted"], font=("Segoe UI", 8)).grid(row=row_index, column=0, sticky="nw", padx=(0, 10), pady=2)
                value = tk.Label(card, text="Esperando datos...", bg=COLORS["white"], fg=COLORS["text"], font=("Segoe UI", 8, "bold"), anchor="w", justify="left", wraplength=380)
                value.grid(row=row_index, column=1, sticky="ew", pady=2)
                value_labels[field] = value

            alarm_row = len(SUMMARY_FIELDS) + 3
            ttk.Separator(card).grid(row=alarm_row, column=0, columnspan=2, sticky="ew", pady=(8, 6))
            alarm_header = tk.Frame(card, bg=COLORS["white"])
            alarm_header.grid(row=alarm_row + 1, column=0, columnspan=2, sticky="ew")
            tk.Label(alarm_header, text="ALARMAS / CONDICIONES", bg=COLORS["white"], fg=COLORS["navy"], font=("Segoe UI", 9, "bold")).pack(side="left")
            alarm_badge = tk.Label(alarm_header, text="SIN DATOS", bg=COLORS["gray_bg"], fg=COLORS["muted"], padx=8, pady=2, font=("Segoe UI", 8, "bold"))
            alarm_badge.pack(side="right")
            alarm_detail = tk.Label(card, text="El Agent todavía no entrega condiciones.", bg=COLORS["white"], fg=COLORS["muted"], font=("Segoe UI", 8), anchor="w", justify="left", wraplength=440)
            alarm_detail.grid(row=alarm_row + 2, column=0, columnspan=2, sticky="ew", pady=(5, 0))

            self.machine_widgets[machine["ip"]] = {
                "status": status,
                "values": value_labels,
                "alarm_badge": alarm_badge,
                "alarm_detail": alarm_detail,
            }
            card.bind(
                "<Configure>",
                lambda event, labels=value_labels, detail=alarm_detail: self._adapt_card_text_wrap(event, labels, detail),
                add="+",
            )

        self._layout_cards()

    @staticmethod
    def _adapt_card_text_wrap(event, value_labels: dict[str, tk.Label], alarm_detail: tk.Label):
        text_width = max(180, event.width - 155)
        for label in value_labels.values():
            label.configure(wraplength=text_width)
        alarm_detail.configure(wraplength=max(220, event.width - 35))

    def start_data_refresh(self):
        if self.refreshing or self.closed:
            return
        if not self.machines:
            self.status_var.set("Primero detecta los tornos.")
            return
        self.refreshing = True
        self.refresh_button.configure(state="disabled")
        self.status_var.set("Consultando datos actuales de los tornos...")
        machines = list(self.machines)

        def worker():
            results = []
            for machine in machines:
                try:
                    data = current(machine["base_url"], machine.get("device_name", ""))
                    observations = data.get("observations", [])
                    results.append({
                        "ip": machine["ip"],
                        "summary": dict(make_summary(observations)),
                        "conditions": extract_condition_summary(observations),
                        "observations": len(observations),
                        "raw": data,
                        "error": None,
                    })
                except Exception as exc:
                    results.append({"ip": machine["ip"], "summary": {}, "conditions": None, "observations": 0, "raw": None, "error": str(exc)})
            self.events.put(("data_done", results))

        threading.Thread(target=worker, name="mtconnect-current", daemon=True).start()

    def _apply_data(self, results: list[dict[str, Any]]):
        now = datetime.now().strftime("%H:%M:%S")
        for result in results:
            ip = result["ip"]
            widgets = self.machine_widgets.get(ip)
            if not widgets:
                continue
            if result["error"]:
                widgets["status"].configure(text="ERROR DE LECTURA", fg=COLORS["red"])
                widgets["alarm_badge"].configure(text="SIN ACTUALIZAR", bg=COLORS["gray_bg"], fg=COLORS["muted"])
                widgets["alarm_detail"].configure(text="No se pudo actualizar la información. Consulta el estado de conexión.")
                continue

            widgets["status"].configure(text=f'Conectado · {result["observations"]} datos · {now}', fg=COLORS["green"])
            for field, label in widgets["values"].items():
                value = result["summary"].get(field, "No publicado por este dispositivo")
                label.configure(text=str(value))

            condition = result["conditions"] or {}
            severity = condition.get("severity", "unknown")
            style = {
                "fault": (COLORS["red_bg"], COLORS["red"]),
                "warning": (COLORS["amber_bg"], COLORS["amber"]),
                "normal": (COLORS["green_bg"], COLORS["green"]),
                "unavailable": (COLORS["gray_bg"], COLORS["muted"]),
                "unknown": (COLORS["gray_bg"], COLORS["muted"]),
            }.get(severity, (COLORS["gray_bg"], COLORS["muted"]))
            count = condition.get("count", 0)
            badge_text = condition.get("status", "SIN DATOS")
            if count:
                badge_text += f" · {count}"
            widgets["alarm_badge"].configure(text=badge_text, bg=style[0], fg=style[1])
            widgets["alarm_detail"].configure(text=condition.get("detail", "Sin información de condiciones."), fg=COLORS["text"] if count else COLORS["muted"])
            self.current_cache[ip] = result["raw"]

        connected = sum(1 for result in results if result["error"] is None)
        self.status_var.set(f"Última actualización: {now} | {connected} de {len(results)} tornos consultados correctamente.")

    # ------------------------------------------------------------------
    # Funciones de variables comunes mediante ThincBridge HTTP
    # ------------------------------------------------------------------
    def _make_bridge_client(self) -> ThincBridgeClient:
        port_text = self.bridge_port_var.get().strip()
        try:
            port = int(port_text)
        except ValueError as exc:
            raise ValueError("El puerto del ThincBridge debe ser un número.") from exc
        return ThincBridgeClient(self.bridge_ip_var.get().strip(), port=port)

    def _run_bridge_task(self, event_name: str, label: str, action: Callable[[], Any]):
        if self.bridge_busy:
            messagebox.showinfo("Operación en curso", "Espera a que termine la operación actual del ThincBridge.")
            return
        try:
            client = self._make_bridge_client()
        except ValueError as exc:
            messagebox.showwarning("ThincBridge", str(exc))
            return
        self.bridge_busy = True
        self.bridge_check_button.configure(state="disabled")
        self.bridge_refresh_button.configure(state="disabled")
        self.read_variable_button.configure(state="disabled")
        self.write_variable_button.configure(state="disabled")
        self.restore_variable_button.configure(state="disabled")
        self.status_var.set(label + "...")

        def worker():
            try:
                result = action(client)
                self.events.put((event_name, result))
            except Exception as exc:
                self.events.put(("bridge_error", (label, str(exc))))

        threading.Thread(target=worker, name="thinc-http-" + event_name, daemon=True).start()

    def check_bridge(self):
        def action(client):
            health = client.health()
            return health
        self._run_bridge_task("bridge_health", "Comprobación ThincBridge", action)

    def refresh_published_variables(self):
        def action(client):
            health = client.health()
            data = client.get_published_variables()
            return {"health": health, "data": data}
        self._run_bridge_task("bridge_published", "Lectura de variables publicadas", action)

    def _parse_variable_index(self) -> int:
        text = self.variable_index_var.get().strip()
        try:
            index = int(text)
        except ValueError as exc:
            raise ValueError("Escribe un índice entero entre 1 y 1000.") from exc
        if not 1 <= index <= 1000:
            raise ValueError("El índice debe estar entre CV1 y CV1000.")
        if self.bridge_variable_count and index > self.bridge_variable_count:
            raise ValueError(f"THINC reporta {self.bridge_variable_count} variables; CV{index} queda fuera de ese límite.")
        return index

    def read_selected_variable(self):
        try:
            index = self._parse_variable_index()
        except ValueError as exc:
            messagebox.showwarning("Variable común", str(exc))
            return

        def action(client):
            health = client.health()
            count = int(health.get("common_variable_count", 0) or 0)
            if count and index > count:
                raise ThincBridgeError(f"THINC reporta {count} variables; CV{index} no está dentro de ese límite.")
            value = client.read_variable(index)
            return {"health": health, "index": index, "result": value}

        self._run_bridge_task("bridge_read", f"Consultando CV{index}", action)

    def write_selected_variable(self):
        try:
            index = self._parse_variable_index()
            value = float(self.variable_new_value_var.get().strip().replace(",", "."))
        except ValueError as exc:
            messagebox.showwarning("Modificar variable", str(exc) or "El nuevo valor no es válido.")
            return
        if self.variable_original_index != index or self.variable_original_value is None:
            messagebox.showwarning("Modificar variable", "Primero consulta la variable para guardar su valor original.")
            return
        if self.variable_last_index != index or self.variable_last_value is None:
            messagebox.showwarning("Modificar variable", "Vuelve a consultar la variable antes de solicitar la escritura.")
            return
        expected_old = self.variable_last_value
        if not messagebox.askyesno(
            "Confirmar escritura CNC",
            f"Se solicitará escribir CV{index} con el valor {value:g}.\n\n"
            f"Valor actual leído: {expected_old:g}\n"
            f"Valor original guardado (solo referencia): {self.variable_original_value:g}\n\n"
            "El valor nuevo permanecerá en el CNC después de escribirlo. No habrá restauración automática.\n\n"
            "Confirma que la máquina está detenida/en condición segura, que conoces el uso y rango permitido de esta variable y que el cambio está autorizado.",
            icon="warning",
        ):
            return

        def action(client):
            result = client.write_variable(index, value, expected_old_value=expected_old)
            return {"index": index, "requested": value, "result": result}
        self._run_bridge_task("bridge_write", f"Escribiendo CV{index}", action)

    def restore_selected_variable(self):
        index = self.variable_original_index
        original = self.variable_original_value
        if index is None or original is None:
            messagebox.showinfo("Restauración", "No hay un valor original guardado para restaurar.")
            return
        if self.variable_last_index != index or self.variable_last_value is None:
            messagebox.showwarning("Restauración", "Consulta nuevamente la variable antes de restaurarla.")
            return
        expected_old = self.variable_last_value
        if not messagebox.askyesno(
            "Restaurar valor original",
            f"Se solicitará restaurar CV{index} a {original:g}.\n\n"
            f"Valor actual leído: {expected_old:g}.\n\n"
            "Confirma que este es el valor original correcto y que la máquina está en condición segura.",
            icon="warning",
        ):
            return

        def action(client):
            result = client.write_variable(index, original, expected_old_value=expected_old)
            return {"index": index, "requested": original, "result": result, "restored": True}
        self._run_bridge_task("bridge_write", f"Restaurando CV{index}", action)

    def _set_write_controls(self):
        try:
            selected_index = int(self.variable_index_var.get().strip())
        except ValueError:
            selected_index = None
        has_original = (
            self.variable_original_value is not None
            and self.variable_original_index == selected_index
            and self.variable_last_value is not None
            and self.variable_last_index == selected_index
        )
        can_write = self.bridge_write_enabled and has_original
        can_restore = (
            can_write
            and self.variable_last_value is not None
            and self.variable_original_value is not None
            and self.variable_last_value != self.variable_original_value
        )
        self.write_variable_button.configure(state="normal" if can_write else "disabled")
        self.restore_variable_button.configure(state="normal" if can_restore else "disabled")

    def _show_bridge_health(self, health: dict[str, Any]):
        self.bridge_variable_count = int(health.get("common_variable_count", 0) or 0)
        self.bridge_write_enabled = health.get("write_enabled") is True and health.get("read_only") is False
        initialized = health.get("initialized") is True
        listener = health.get("listener_running") is True
        if health.get("ok") and initialized and listener:
            self.bridge_status_var.set("CONECTADO")
            self.bridge_status_label.configure(fg=COLORS["green"])
        else:
            self.bridge_status_var.set("RESPUESTA INCOMPLETA")
            self.bridge_status_label.configure(fg=COLORS["amber"])
        mode = "ESCRITURA HABILITADA" if self.bridge_write_enabled else "SOLO LECTURA / ESCRITURA BLOQUEADA"
        self.bridge_info_var.set(
            f"Servicio: {health.get('service', 'ThincBridge')} · "
            f"THINC inicializado: {'Sí' if initialized else 'No'} · "
            f"Listener: {'Activo' if listener else 'Inactivo'} · "
            f"Capacidad THINC: {self.bridge_variable_count or 'No indicada'} · {mode}"
        )
        self._set_write_controls()

    def _show_published_variables(self, payload: dict[str, Any]):
        health = payload.get("health", {})
        data = payload.get("data", {})
        self._show_bridge_health(health)
        for row in self.variables_table.get_children():
            self.variables_table.delete(row)
        self.published_cache.clear()
        for item in data.get("variables", []):
            try:
                index = int(item["index"])
                value = float(item["value"])
            except (KeyError, TypeError, ValueError):
                continue
            self.published_cache[index] = value
            self.variables_table.insert("", "end", values=(f"CV{index}", f"{value:.12g}"))
        self.variable_source_var.set(
            f"MTConnect publica CV{data.get('start_index', '—')} a CV{data.get('end_index', '—')} "
            f"({data.get('count', len(self.published_cache))} variables). "
            f"Capacidad de THINC: {self.bridge_variable_count or 'no indicada'}."
        )
        self.status_var.set("Rango publicado actualizado desde ThincBridge.")

    def _process_events(self):
        if self.closed:
            return
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "discovery_done":
                    self.scanning = False
                    self.scan_button.configure(state="normal")
                    self.machines = [item for item in payload if item.get("is_okuma")]
                    self._render_cards()
                    self.status_var.set(f"Detección terminada: {len(self.machines)} tornos Okuma.")
                    if self.machines:
                        self._set_bridge_ip_from_selected_machine()
                        self.start_data_refresh()
                elif event == "discovery_error":
                    self.scanning = False
                    self.scan_button.configure(state="normal")
                    self.status_var.set(f"Error de detección: {payload}")
                elif event == "data_done":
                    self.refreshing = False
                    self.refresh_button.configure(state="normal")
                    self._apply_data(payload)
                elif event == "bridge_health":
                    self._finish_bridge_task()
                    self._show_bridge_health(payload)
                    self.status_var.set("ThincBridge consultado correctamente.")
                elif event == "bridge_published":
                    self._finish_bridge_task()
                    self._show_published_variables(payload)
                elif event == "bridge_read":
                    self._finish_bridge_task()
                    self._show_bridge_health(payload.get("health", {}))
                    result = payload["result"]
                    value = result.get("value", result.get("verified_value"))
                    if value is None:
                        self.variable_source_var.set("El puente respondió, pero no incluyó el valor leído.")
                        self.status_var.set("La respuesta de lectura está incompleta.")
                        continue
                    value = float(value)
                    index = int(payload["index"])
                    self.variable_current_value_var.set(f"{value:.12g}")
                    self.variable_source_var.set(f"Lectura correcta de CV{index}. Fuente: {result.get('source', 'ThincBridge')}. La primera lectura se conserva como referencia temporal para restauración manual durante esta sesión.")
                    if self.variable_original_index != index or self.variable_original_value is None:
                        self.variable_original_index = index
                        self.variable_original_value = value
                    self.variable_last_index = index
                    self.variable_last_value = value
                    self._set_write_controls()
                    self.status_var.set(f"CV{index} leída correctamente.")
                elif event == "bridge_write":
                    self._finish_bridge_task()
                    index = payload["index"]
                    result = payload.get("result", {})
                    verified = result.get("verified_value", result.get("value", payload.get("requested")))
                    if result.get("verified") is not True:
                        self.variable_source_var.set("El puente no confirmó la escritura. Consulta nuevamente CV antes de realizar otra operación.")
                        self.status_var.set(f"CV{index}: escritura sin verificación confirmada.")
                        continue
                    try:
                        verified_number = float(verified)
                    except (TypeError, ValueError):
                        self.variable_source_var.set("El puente no devolvió un valor verificable después de la escritura.")
                        self.status_var.set(f"CV{index}: respuesta de verificación incompleta.")
                        continue
                    self.variable_current_value_var.set(f"{verified_number:.12g}")
                    self.variable_last_index = index
                    self.variable_last_value = verified_number
                    if payload.get("restored"):
                        self.variable_source_var.set(f"CV{index} restaurada manualmente al valor original {verified_number:.12g}. Verifica también el estado de la máquina.")
                    else:
                        self.variable_source_var.set(f"Escritura de CV{index} verificada: {verified_number:.12g}. El valor permanece en el CNC hasta una nueva modificación o restauración manual.")
                    self.status_var.set(f"Operación de CV{index} confirmada por ThincBridge.")
                    self._set_write_controls()
                elif event == "bridge_error":
                    self._finish_bridge_task()
                    label, detail = payload
                    self.bridge_status_var.set("ERROR / NO DISPONIBLE" if "HTTP" in detail or "conectar" in detail.lower() else "OPERACIÓN RECHAZADA")
                    self.bridge_status_label.configure(fg=COLORS["red"])
                    self.bridge_info_var.set(detail)
                    self.status_var.set(f"{label}: {detail}")
        except queue.Empty:
            pass
        self.root.after(150, self._process_events)

    def _finish_bridge_task(self):
        self.bridge_busy = False
        self.bridge_check_button.configure(state="normal")
        self.bridge_refresh_button.configure(state="normal")
        self.read_variable_button.configure(state="normal")
        self._set_write_controls()

    def _set_bridge_ip_from_selected_machine(self):
        if self.machines and not self.bridge_ip_var.get().strip():
            self.bridge_ip_var.set(str(self.machines[0].get("ip", "")))

    def periodic_refresh(self):
        if self.closed:
            return
        self.start_data_refresh()
        self.root.after(self.REFRESH_INTERVAL_MS, self.periodic_refresh)

    def periodic_discovery(self):
        if self.closed:
            return
        self.start_discovery()
        self.root.after(self.DISCOVERY_INTERVAL_MS, self.periodic_discovery)

    def close(self):
        self.closed = True
        self.root.destroy()
