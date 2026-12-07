"""Interfaz principal de OKUMA CENTRAL MONITOR V1.5."""
from __future__ import annotations

import ipaddress
import queue
import threading
import tkinter as tk
from datetime import datetime
from tkinter import ttk, messagebox
from typing import Any, Callable

from mtconnect.discovery import discover_agents
from mtconnect.client import current, probe
from mtconnect.parser import make_summary
from ui.compensation_calculator import CompensationCalculator
from thinc.http_client import ThincBridgeClient, ThincBridgeError


APP_TITLE = "OKUMA CENTRAL MONITOR"
APP_VERSION = "V1.6.0 · THINC BRIDGE V3.2"

COLORS = {
    "navy": "#132B45",
    "navy_2": "#1C4268",
    "blue": "#1677C8",
    "blue_dark": "#105F9F",
    "cyan": "#20A4C7",
    "bg": "#F3F6FA",
    "white": "#FFFFFF",
    "text": "#182536",
    "muted": "#65758B",
    "border": "#DCE5EF",
    "green": "#16794B",
    "green_bg": "#E8F6EE",
    "red": "#B42318",
    "red_bg": "#FDEDEC",
    "amber": "#946200",
    "amber_bg": "#FFF5D9",
    "gray_bg": "#EEF3F8",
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


def bridge_health_is_connected(health: dict[str, Any]) -> bool:
    """True únicamente cuando /health confirma puente, THINC y listener activos."""
    return (
        health.get("ok") is True
        and health.get("initialized") is True
        and health.get("listener_running") is True
    )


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
    BRIDGE_POLL_INTERVAL_MS = 10_000
    BRIDGE_HEALTH_TIMEOUT_S = 4.0
    BRIDGE_FAILURES_BEFORE_ALERT = 3
    BRIDGE_PORT_DEFAULT = "5010"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"{APP_TITLE} {APP_VERSION}")
        self.root.minsize(1024, 700)
        self.root.configure(bg=COLORS["bg"])
        self._start_maximized()

        self.events: queue.Queue = queue.Queue()
        self.machines: list[dict[str, Any]] = []
        self.selected_machine_ip: str | None = None
        self.selected_machine_identity: str | None = None
        self.machine_data_cache: dict[str, dict[str, Any]] = {}
        self.discovery_bridge_inflight: set[str] = set()
        self.machine_data_inflight: set[str] = set()
        self.detail_value_labels: dict[str, tk.Label] = {}
        self.current_cache: dict[str, dict[str, Any]] = {}

        self.scanning = False
        self.refreshing = False
        self.bridge_busy = False
        self.bridge_auto_check_inflight = False
        self.bridge_auto_check_token = 0
        self.bridge_consecutive_failures = 0
        self.bridge_alert_shown = False
        self.bridge_last_error = ""
        self.closed = False
        self._fullscreen = False

        self.status_var = tk.StringVar(value="Iniciando aplicación...")
        self.count_var = tk.StringVar(value="0 tornos detectados")

        self.bridge_ip_var = tk.StringVar()  # IP interna de la máquina seleccionada.
        self.selected_machine_label = tk.StringVar(value="Ningún torno seleccionado")
        self.bridge_port_var = tk.StringVar(value=self.BRIDGE_PORT_DEFAULT)
        self.bridge_status_var = tk.StringVar(value="NO COMPROBADO")
        self.bridge_info_var = tk.StringVar(value="Selecciona un torno; la conexión con ThincBridge se supervisará automáticamente.")
        self.variable_index_var = tk.StringVar(value="5")
        self.variable_new_value_var = tk.StringVar()
        self.variable_current_value_var = tk.StringVar(value="—")
        self.variable_source_var = tk.StringVar(value="Selecciona un torno detectado para consultar variables comunes.")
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
        self.root.after(150, self._process_events)
        self.root.after(500, self.start_discovery)
        self.root.after(self.REFRESH_INTERVAL_MS, self.periodic_refresh)
        self.root.after(self.DISCOVERY_INTERVAL_MS, self.periodic_discovery)
        self.root.after(self.BRIDGE_POLL_INTERVAL_MS, self.periodic_bridge_health)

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

    def _configure_styles(self):
        c = COLORS
        self.root.configure(bg=c["bg"])
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=c["bg"])
        style.configure("Page.TFrame", background=c["bg"])
        style.configure("TLabel", background=c["bg"], foreground=c["text"], font=("Segoe UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI", 21, "bold"), foreground=c["navy"], background=c["bg"])
        style.configure("Subtitle.TLabel", font=("Segoe UI", 9), foreground=c["muted"], background=c["bg"])
        style.configure("TButton", font=("Segoe UI", 9, "bold"), padding=(13, 8), background="#E8EEF5", foreground=c["navy"], borderwidth=0)
        style.map("TButton", background=[("active", "#D9E5F1"), ("disabled", "#EDF1F5")], foreground=[("disabled", "#94A3B8")])
        style.configure("Accent.TButton", font=("Segoe UI", 9, "bold"), padding=(14, 9), background=c["blue"], foreground=c["white"], borderwidth=0)
        style.map("Accent.TButton", background=[("active", c["blue_dark"]), ("disabled", "#A8C6DF")], foreground=[("disabled", "#F7FAFC")])
        style.configure("Secondary.TButton", font=("Segoe UI", 9, "bold"), padding=(12, 8), background="#EAF0F6", foreground=c["navy"], borderwidth=0)
        style.map("Secondary.TButton", background=[("active", "#DCE7F1")])
        style.configure("TNotebook", background=c["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", background="#E8EEF5", foreground=c["muted"], padding=(21, 12), font=("Segoe UI", 9, "bold"), borderwidth=0)
        style.map("TNotebook.Tab", background=[("selected", c["white"]), ("active", "#DCE8F3")], foreground=[("selected", c["blue"]), ("active", c["navy"])])
        style.configure("Treeview", rowheight=32, font=("Segoe UI", 9), background=c["white"], fieldbackground=c["white"], foreground=c["text"], borderwidth=0)
        style.configure("Treeview.Heading", font=("Segoe UI", 9, "bold"), background="#E9F0F7", foreground=c["navy"], padding=(10, 9), relief="flat")
        style.map("Treeview", background=[("selected", "#DCEEFF")], foreground=[("selected", c["navy"])])
        style.configure("TEntry", padding=(9, 8), fieldbackground=c["white"], foreground=c["text"], bordercolor=c["border"], lightcolor=c["border"], darkcolor=c["border"])
        style.configure("Input.TEntry", padding=(9, 8), fieldbackground=c["white"], foreground=c["text"])
        style.configure("Card.TLabelframe", background=c["white"], bordercolor=c["border"], relief="solid", padding=12)
        style.configure("Card.TLabelframe.Label", background=c["white"], foreground=c["navy"], font=("Segoe UI", 10, "bold"))
        style.configure("TSeparator", background=c["border"])

    # ------------------------------------------------------------------
    # Construcción de interfaz
    # ------------------------------------------------------------------
    def _build_interface(self):
        c = COLORS
        header = tk.Frame(self.root, bg=c["navy"], height=88)
        header.pack(fill="x")
        header.pack_propagate(False)
        accent = tk.Frame(header, bg=c["cyan"], width=5)
        accent.pack(side="left", fill="y")
        brand = tk.Frame(header, bg=c["navy"])
        brand.pack(side="left", fill="y", padx=(18, 0))
        logo = tk.Label(brand, text="OC", bg=c["navy_2"], fg=c["white"], font=("Segoe UI", 15, "bold"), padx=12, pady=7)
        logo.pack(side="left", pady=15, padx=(0, 14))
        title_block = tk.Frame(brand, bg=c["navy"])
        title_block.pack(side="left", pady=14)
        tk.Label(title_block, text=APP_TITLE, bg=c["navy"], fg=c["white"], font=("Segoe UI", 17, "bold")).pack(anchor="w")
        tk.Label(title_block, text="MONITOREO INDUSTRIAL  ·  MTConnect  ·  THINC API", bg=c["navy"], fg="#B8C9DC", font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(2, 0))
        right = tk.Frame(header, bg=c["navy"])
        right.pack(side="right", padx=22)
        tk.Label(right, text="APLICACIÓN CENTRAL", bg=c["navy_2"], fg="#DDEBFA", padx=12, pady=7, font=("Segoe UI", 8, "bold")).pack(anchor="e", pady=(16, 4))
        tk.Label(right, text=APP_VERSION, bg=c["navy"], fg="#A9BED4", font=("Segoe UI", 8)).pack(anchor="e")

        content = tk.Frame(self.root, bg=c["bg"], padx=16, pady=14)
        content.pack(fill="both", expand=True)
        self.notebook = ttk.Notebook(content)
        self.notebook.pack(fill="both", expand=True)

        self.monitor_tab = ttk.Frame(self.notebook, padding=(15, 14), style="Page.TFrame")
        self.variables_tab = ttk.Frame(self.notebook, padding=(15, 14), style="Page.TFrame")
        self.compensations_tab = ttk.Frame(self.notebook, padding=(15, 14), style="Page.TFrame")

        self.notebook.add(self.monitor_tab, text="  ◉  MONITOREO  ")
        self.notebook.add(self.variables_tab, text="  ▦  VARIABLES COMUNES  ")
        self.notebook.add(self.compensations_tab, text="  ∆  COMPENSACIONES  ")

        self._build_monitoring()
        self._build_variables_tab()
        self.compensation_panel = CompensationCalculator(self.compensations_tab)
        self.compensation_panel.pack(fill="both", expand=True)

        footer = tk.Frame(self.root, bg="#E8EEF5", height=30, padx=18)
        footer.pack(fill="x", side="bottom")
        footer.pack_propagate(False)
        tk.Label(footer, text="●", bg="#E8EEF5", fg=c["cyan"], font=("Segoe UI", 8, "bold")).pack(side="left", pady=5)
        tk.Label(footer, textvariable=self.status_var, bg="#E8EEF5", fg=c["muted"], font=("Segoe UI", 8), anchor="w").pack(side="left", padx=(7, 10), fill="x", expand=True)
        tk.Label(footer, text="F11  Pantalla completa     ESC  Salir", bg="#E8EEF5", fg=c["muted"], font=("Segoe UI", 8)).pack(side="right", pady=5)

    def _build_monitoring(self):
        """Construye Monitoreo con tabla compacta y panel fijo de detalle."""
        c = COLORS
        heading = tk.Frame(self.monitor_tab, bg=c["bg"])
        heading.pack(fill="x", pady=(0, 10))
        tk.Label(heading, text="Estado de equipos", bg=c["bg"], fg=c["navy"], font=("Segoe UI", 19, "bold")).pack(anchor="w")
        tk.Label(
            heading,
            text="Los tornos aparecen conforme se validan sus agentes MTConnect. Selecciona una fila para consultar sus datos.",
            bg=c["bg"], fg=c["muted"], font=("Segoe UI", 9),
        ).pack(anchor="w", pady=(2, 0))

        toolbar = tk.Frame(self.monitor_tab, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=13, pady=9)
        toolbar.pack(fill="x", pady=(0, 9))
        left = tk.Frame(toolbar, bg=c["white"])
        left.pack(side="left")
        self.scan_button = ttk.Button(left, text="⌕  Detectar tornos", command=self.start_discovery, style="Accent.TButton")
        self.scan_button.pack(side="left")
        self.refresh_button = ttk.Button(left, text="↻  Actualizar datos", command=self.start_data_refresh, style="Secondary.TButton")
        self.refresh_button.pack(side="left", padx=(8, 0))
        right = tk.Frame(toolbar, bg=c["white"])
        right.pack(side="right")
        tk.Label(right, text="DISPOSITIVOS ENCONTRADOS", bg=c["white"], fg=c["muted"], font=("Segoe UI", 7, "bold")).pack(anchor="e")
        tk.Label(right, textvariable=self.count_var, bg=c["white"], fg=c["navy"], font=("Segoe UI", 11, "bold")).pack(anchor="e", pady=(1, 0))

        table_card = tk.Frame(self.monitor_tab, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=10, pady=9)
        table_card.pack(fill="x", pady=(0, 9))
        table_header = tk.Frame(table_card, bg=c["white"])
        table_header.pack(fill="x", pady=(0, 6))
        tk.Label(table_header, text="TORNOS DETECTADOS", bg=c["white"], fg=c["navy"], font=("Segoe UI", 9, "bold")).pack(side="left")
        self.machine_list_hint_var = tk.StringVar(value="Buscando dispositivos MTConnect...")
        tk.Label(table_header, textvariable=self.machine_list_hint_var, bg=c["white"], fg=c["muted"], font=("Segoe UI", 8)).pack(side="right")

        tree_host = tk.Frame(table_card, bg=c["white"])
        tree_host.pack(fill="x")
        columns = ("device", "ip", "mtconnect", "bridge")
        self.machine_tree = ttk.Treeview(tree_host, columns=columns, show="headings", height=5, selectmode="browse")
        self.machine_tree.heading("device", text="EQUIPO")
        self.machine_tree.heading("ip", text="DIRECCIÓN IP")
        self.machine_tree.heading("mtconnect", text="MTCONNECT")
        self.machine_tree.heading("bridge", text="THINC BRIDGE")
        self.machine_tree.column("device", width=235, minwidth=150, anchor="w", stretch=True)
        self.machine_tree.column("ip", width=155, minwidth=130, anchor="center", stretch=False)
        self.machine_tree.column("mtconnect", width=145, minwidth=115, anchor="center", stretch=False)
        self.machine_tree.column("bridge", width=175, minwidth=140, anchor="center", stretch=False)
        table_scroll = ttk.Scrollbar(tree_host, orient="vertical", command=self.machine_tree.yview)
        self.machine_tree_scrollbar = table_scroll
        self.machine_tree.configure(yscrollcommand=table_scroll.set)
        self.machine_tree.tag_configure("bridge_ok", foreground=c["green"])
        self.machine_tree.tag_configure("bridge_pending", foreground=c["amber"])
        self.machine_tree.tag_configure("bridge_bad", foreground=c["red"])
        self.machine_tree.pack(side="left", fill="x", expand=True)
        # La barra solo aparece cuando la lista supera las filas visibles.
        self.machine_tree_scrollbar.pack_forget()
        self.machine_tree.bind("<<TreeviewSelect>>", self._on_machine_tree_select)
        self.machine_tree.bind("<Double-1>", lambda _event: self._open_selected_variables())

        detail_card = tk.Frame(self.monitor_tab, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=12, pady=10)
        detail_card.pack(fill="both", expand=True)
        detail_header = tk.Frame(detail_card, bg=c["white"])
        detail_header.pack(fill="x", pady=(0, 7))
        detail_title_block = tk.Frame(detail_header, bg=c["white"])
        detail_title_block.pack(side="left", fill="x", expand=True)
        self.detail_title_var = tk.StringVar(value="Selecciona un torno")
        self.detail_status_var = tk.StringVar(value="SIN SELECCIÓN")
        tk.Label(detail_title_block, textvariable=self.detail_title_var, bg=c["white"], fg=c["navy"], font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.detail_status_label = tk.Label(detail_header, textvariable=self.detail_status_var, bg=c["gray_bg"], fg=c["muted"], padx=9, pady=4, font=("Segoe UI", 7, "bold"))
        self.detail_status_label.pack(side="right")

        metrics = tk.Frame(detail_card, bg=c["white"])
        metrics.pack(fill="x", expand=False)
        self.detail_value_labels = {}
        for index, field in enumerate(SUMMARY_FIELDS):
            row, col = divmod(index, 4)
            cell = tk.Frame(metrics, bg="#F7FAFD", padx=8, pady=5, highlightbackground=c["border"], highlightthickness=1)
            cell.grid(row=row, column=col, sticky="nsew", padx=3, pady=3)
            metrics.columnconfigure(col, weight=1, uniform="metric")
            tk.Label(cell, text=field.upper(), bg="#F7FAFD", fg=c["muted"], font=("Segoe UI", 7, "bold")).pack(anchor="w")
            value_label = tk.Label(cell, text="—", bg="#F7FAFD", fg=c["text"], font=("Segoe UI", 9, "bold"), anchor="w", justify="left", wraplength=180)
            value_label.pack(anchor="w", fill="x", pady=(2, 0))
            self.detail_value_labels[field] = value_label

        alarm = tk.Frame(detail_card, bg="#F7FAFD", padx=10, pady=7)
        alarm.pack(fill="both", expand=True, pady=(7, 0))
        alarm_header = tk.Frame(alarm, bg="#F7FAFD")
        alarm_header.pack(fill="x")
        tk.Label(alarm_header, text="ALARMAS Y CONDICIONES", bg="#F7FAFD", fg=c["navy"], font=("Segoe UI", 8, "bold")).pack(side="left")
        self.detail_alarm_badge = tk.Label(alarm_header, text="SIN DATOS", bg=c["gray_bg"], fg=c["muted"], padx=8, pady=3, font=("Segoe UI", 7, "bold"))
        self.detail_alarm_badge.pack(side="right")
        self.detail_alarm_var = tk.StringVar(value="Selecciona un torno para consultar su información publicada por MTConnect.")
        self.detail_alarm_label = tk.Label(alarm, textvariable=self.detail_alarm_var, bg="#F7FAFD", fg=c["muted"], font=("Segoe UI", 8), anchor="w", justify="left", wraplength=1000)
        self.detail_alarm_label.pack(fill="x", anchor="w", pady=(4, 0))

        detail_actions = tk.Frame(detail_card, bg=c["white"])
        detail_actions.pack(fill="x", pady=(7, 0))
        self.open_variables_button = ttk.Button(detail_actions, text="Abrir Variables comunes  →", command=self._open_selected_variables, style="Secondary.TButton", state="disabled")
        self.open_variables_button.pack(side="right")

    def _build_variables_tab(self):
        c = COLORS
        heading = tk.Frame(self.variables_tab, bg=c["bg"])
        heading.pack(fill="x", pady=(0, 12))
        tk.Label(heading, text="Variables comunes", bg=c["bg"], fg=c["navy"], font=("Segoe UI", 19, "bold")).pack(anchor="w")
        tk.Label(heading, text="Consulta y modifica variables del control mediante ThincBridge V3.2 y THINC API.", bg=c["bg"], fg=c["muted"], font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))

        intro = tk.Frame(self.variables_tab, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=15, pady=12)
        intro.pack(fill="x", pady=(0, 11))
        top = tk.Frame(intro, bg=c["white"])
        top.pack(fill="x")
        tk.Label(top, text="CONEXIÓN THINCBRIDGE", bg=c["white"], fg=c["navy"], font=("Segoe UI", 9, "bold")).pack(side="left")
        self.bridge_status_label = tk.Label(top, textvariable=self.bridge_status_var, bg=c["amber_bg"], fg=c["amber"], padx=10, pady=4, font=("Segoe UI", 8, "bold"))
        self.bridge_status_label.pack(side="right")
        info = tk.Label(intro, text="Selecciona un torno desde Monitoreo. La conexión con ThincBridge se comprueba automáticamente cada 10 segundos mediante TCP 5010. La escritura requiere que THINC esté inicializado, el listener activo y la escritura permitida. Los cambios permanecen en el CNC hasta que se realice otra modificación o restauración.", bg=c["white"], fg=c["muted"], wraplength=1150, justify="left", font=("Segoe UI", 9))
        info.pack(anchor="w", pady=(7, 10))
        row = tk.Frame(intro, bg=c["white"])
        row.pack(fill="x")
        tk.Label(row, text="TORNO", bg=c["white"], fg=c["muted"], font=("Segoe UI", 8, "bold")).pack(side="left")
        tk.Label(row, textvariable=self.selected_machine_label, bg=c["white"], fg=c["navy"], font=("Segoe UI", 10, "bold")).pack(side="left", padx=(8, 20))
        tk.Label(row, text="PUERTO  5010", bg=c["gray_bg"], fg=c["navy"], padx=9, pady=5, font=("Segoe UI", 8, "bold")).pack(side="left")
        self.bridge_refresh_button = ttk.Button(row, text="Actualizar rango publicado", command=self.refresh_published_variables, style="Secondary.TButton")
        self.bridge_refresh_button.pack(side="right")
        tk.Label(intro, textvariable=self.bridge_info_var, bg=c["white"], fg=c["muted"], wraplength=1120, justify="left", font=("Segoe UI", 8)).pack(anchor="w", pady=(9, 0))

        body = tk.Frame(self.variables_tab, bg=c["bg"])
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        variable_card = tk.Frame(body, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=15, pady=14)
        variable_card.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        list_card = tk.Frame(body, bg=c["white"], highlightbackground=c["border"], highlightthickness=1, padx=13, pady=13)
        list_card.grid(row=0, column=1, sticky="nsew", padx=(7, 0))

        tk.Label(variable_card, text="CONSULTA Y MODIFICACIÓN", bg=c["white"], fg=c["navy"], font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=4, sticky="w")
        tk.Label(variable_card, text="Selecciona el índice y consulta el valor actual antes de solicitar un cambio.", bg=c["white"], fg=c["muted"], font=("Segoe UI", 8)).grid(row=1, column=0, columnspan=4, sticky="w", pady=(3, 13))
        tk.Label(variable_card, text="ÍNDICE CV", bg=c["white"], fg=c["muted"], font=("Segoe UI", 8, "bold")).grid(row=2, column=0, sticky="w")
        ttk.Entry(variable_card, textvariable=self.variable_index_var, width=12, style="Input.TEntry").grid(row=3, column=0, sticky="ew", padx=(0, 8), pady=(5, 12))
        tk.Label(variable_card, text="VALOR ACTUAL", bg=c["white"], fg=c["muted"], font=("Segoe UI", 8, "bold")).grid(row=2, column=1, sticky="w")
        tk.Label(variable_card, textvariable=self.variable_current_value_var, bg="#F0F6FC", fg=c["navy"], padx=12, pady=8, font=("Segoe UI", 13, "bold"), anchor="w").grid(row=3, column=1, sticky="ew", padx=(0, 8), pady=(5, 12))
        self.read_variable_button = ttk.Button(variable_card, text="Consultar CV", command=self.read_selected_variable, style="Accent.TButton")
        self.read_variable_button.grid(row=3, column=2, sticky="ew", pady=(5, 12))
        variable_card.columnconfigure(1, weight=1)
        ttk.Separator(variable_card, orient="horizontal").grid(row=4, column=0, columnspan=4, sticky="ew", pady=(0, 12))
        tk.Label(variable_card, text="NUEVO VALOR", bg=c["white"], fg=c["muted"], font=("Segoe UI", 8, "bold")).grid(row=5, column=0, sticky="w")
        ttk.Entry(variable_card, textvariable=self.variable_new_value_var, width=18, style="Input.TEntry").grid(row=6, column=0, sticky="ew", padx=(0, 8), pady=(5, 8))
        self.write_variable_button = ttk.Button(variable_card, text="Modificar variable", command=self.write_selected_variable, state="disabled", style="Accent.TButton")
        self.write_variable_button.grid(row=6, column=1, sticky="ew", padx=(0, 8), pady=(5, 8))
        self.restore_variable_button = ttk.Button(variable_card, text="Restaurar valor original", command=self.restore_selected_variable, state="disabled", style="Secondary.TButton")
        self.restore_variable_button.grid(row=6, column=2, sticky="ew", pady=(5, 8))
        tk.Label(variable_card, textvariable=self.variable_source_var, bg=c["white"], fg=c["muted"], wraplength=650, justify="left", font=("Segoe UI", 8)).grid(row=7, column=0, columnspan=4, sticky="w", pady=(9, 0))

        tk.Label(list_card, text="RANGO PUBLICADO", bg=c["white"], fg=c["navy"], font=("Segoe UI", 10, "bold")).pack(anchor="w")
        tk.Label(list_card, text="Variables disponibles en la lectura actual de MTConnect.", bg=c["white"], fg=c["muted"], font=("Segoe UI", 8)).pack(anchor="w", pady=(3, 10))
        table_host = tk.Frame(list_card, bg=c["white"])
        table_host.pack(fill="both", expand=True)
        columns = ("index", "value")
        self.variables_table = ttk.Treeview(table_host, columns=columns, show="headings", height=10)
        self.variables_table.heading("index", text="VARIABLE")
        self.variables_table.heading("value", text="VALOR LEÍDO")
        self.variables_table.column("index", width=110, anchor="center")
        self.variables_table.column("value", width=140, anchor="e")
        table_scroll = ttk.Scrollbar(table_host, orient="vertical", command=self.variables_table.yview)
        self.variables_table.configure(yscrollcommand=table_scroll.set)
        self.variables_table.tag_configure("odd", background="#F7FAFD")
        self.variables_table.tag_configure("even", background=c["white"])
        self.variables_table.pack(side="left", fill="both", expand=True)
        table_scroll.pack(side="right", fill="y")

    # ------------------------------------------------------------------
    # Monitoreo de equipos y condiciones
    # ------------------------------------------------------------------
    def _on_machine_tree_select(self, _event=None):
        if getattr(self, "_rendering_machine_table", False):
            return
        selected = self.machine_tree.selection()
        if not selected:
            return
        machine_ip = str(selected[0])
        if machine_ip != self.selected_machine_ip:
            self.select_machine(machine_ip)

    def _open_selected_variables(self):
        if not self.selected_machine_ip:
            return
        self.notebook.select(self.variables_tab)

    def _machine_sort_key(self, machine: dict[str, Any]):
        try:
            return ipaddress.ip_address(str(machine.get("ip", "0.0.0.0")))
        except ValueError:
            return ipaddress.ip_address("0.0.0.0")

    def _machine_bridge_text(self, machine: dict[str, Any]) -> tuple[str, str]:
        state = machine.get("bridge_check_state", "unchecked")
        if state == "pending":
            return "Comprobando...", "bridge_pending"
        if state == "checked" and machine.get("bridge_available") is True:
            return "Disponible", "bridge_ok"
        if state == "checked" and machine.get("bridge_available") is False:
            return "No disponible", "bridge_bad"
        return "Sin comprobar", "bridge_pending"

    def _update_machine_row(self, machine_ip: str):
        machine = next((item for item in self.machines if item.get("ip") == machine_ip), None)
        if not machine:
            return
        cached = self.machine_data_cache.get(machine_ip)
        if cached is None:
            mtconnect_state = "Detectado"
        elif cached.get("error"):
            mtconnect_state = "Error de lectura"
        else:
            mtconnect_state = "En línea"
        bridge_text, tag = self._machine_bridge_text(machine)
        values = (
            machine.get("device_name") or "Dispositivo Okuma",
            machine_ip,
            mtconnect_state,
            bridge_text,
        )
        if self.machine_tree.exists(machine_ip):
            self.machine_tree.item(machine_ip, values=values, tags=(tag,))
        else:
            self.machine_tree.insert("", "end", iid=machine_ip, values=values, tags=(tag,))

    def _render_machine_table(self):
        self._rendering_machine_table = True
        try:
            existing = set(self.machine_tree.get_children())
            wanted = {str(item.get("ip")) for item in self.machines}
            for item_id in existing - wanted:
                self.machine_tree.delete(item_id)
            for position, machine in enumerate(sorted(self.machines, key=self._machine_sort_key)):
                machine_ip = str(machine["ip"])
                self._update_machine_row(machine_ip)
                self.machine_tree.move(machine_ip, "", position)
            row_count = len(self.machines)
            visible_rows = max(3, min(6, row_count))
            self.machine_tree.configure(height=visible_rows)
            if row_count > visible_rows:
                if not self.machine_tree_scrollbar.winfo_manager():
                    self.machine_tree_scrollbar.pack(side="right", fill="y")
            elif self.machine_tree_scrollbar.winfo_manager():
                self.machine_tree_scrollbar.pack_forget()
            self.count_var.set(f"{row_count} tornos detectados")
            if self.scanning:
                self.machine_list_hint_var.set("Buscando en las redes disponibles...")
            elif self.machines:
                self.machine_list_hint_var.set("Selecciona una fila para ver el detalle")
            else:
                self.machine_list_hint_var.set("No se encontraron tornos Okuma")

            if self.selected_machine_ip and self.machine_tree.exists(self.selected_machine_ip):
                self.machine_tree.selection_set(self.selected_machine_ip)
                self.machine_tree.focus(self.selected_machine_ip)
        finally:
            self._rendering_machine_table = False

    def _render_selected_machine_details(self):
        machine = next((item for item in self.machines if item.get("ip") == self.selected_machine_ip), None)
        if not machine:
            self.detail_title_var.set("Selecciona un torno")
            self.detail_status_var.set("SIN SELECCIÓN")
            self.detail_status_label.configure(bg=COLORS["gray_bg"], fg=COLORS["muted"])
            for label in self.detail_value_labels.values():
                label.configure(text="—")
            self.detail_alarm_badge.configure(text="SIN DATOS", bg=COLORS["gray_bg"], fg=COLORS["muted"])
            self.detail_alarm_var.set("Selecciona un torno para consultar su información publicada por MTConnect.")
            self.open_variables_button.configure(state="disabled")
            return

        self.detail_title_var.set(f'{machine.get("device_name") or "Torno Okuma"}  ·  {machine.get("ip")}')
        cached = self.machine_data_cache.get(str(machine["ip"]))
        if cached is None:
            self.detail_status_var.set("ESPERANDO LECTURA")
            self.detail_status_label.configure(bg=COLORS["amber_bg"], fg=COLORS["amber"])
            for label in self.detail_value_labels.values():
                label.configure(text="Esperando datos MTConnect")
            self.detail_alarm_badge.configure(text="SIN DATOS", bg=COLORS["gray_bg"], fg=COLORS["muted"])
            self.detail_alarm_var.set("El equipo fue detectado. La primera lectura de datos operativos está pendiente.")
        elif cached.get("error"):
            self.detail_status_var.set("ERROR DE LECTURA")
            self.detail_status_label.configure(bg=COLORS["red_bg"], fg=COLORS["red"])
            for label in self.detail_value_labels.values():
                label.configure(text="No disponible")
            self.detail_alarm_badge.configure(text="SIN ACTUALIZAR", bg=COLORS["gray_bg"], fg=COLORS["muted"])
            self.detail_alarm_var.set("No se pudo actualizar la información MTConnect. Comprueba la conectividad del equipo.")
        else:
            self.detail_status_var.set(f'EN LÍNEA · {cached.get("read_time", "")}'.strip())
            self.detail_status_label.configure(bg=COLORS["green_bg"], fg=COLORS["green"])
            summary = cached.get("summary", {})
            for field, label in self.detail_value_labels.items():
                label.configure(text=str(summary.get(field, "No publicado por este dispositivo")))
            condition = cached.get("conditions") or {}
            severity = condition.get("severity", "unknown")
            style = {
                "fault": (COLORS["red_bg"], COLORS["red"]),
                "warning": (COLORS["amber_bg"], COLORS["amber"]),
                "normal": (COLORS["green_bg"], COLORS["green"]),
                "unavailable": (COLORS["gray_bg"], COLORS["muted"]),
                "unknown": (COLORS["gray_bg"], COLORS["muted"]),
            }.get(severity, (COLORS["gray_bg"], COLORS["muted"]))
            badge_text = condition.get("status", "SIN DATOS")
            if condition.get("count"):
                badge_text += f' · {condition["count"]}'
            self.detail_alarm_badge.configure(text=badge_text, bg=style[0], fg=style[1])
            self.detail_alarm_var.set(condition.get("detail", "Sin información de condiciones."))
        self.open_variables_button.configure(state="normal")

    def _start_discovery_bridge_check(self, machine_ip: str):
        if machine_ip in self.discovery_bridge_inflight or self.closed:
            return
        self.discovery_bridge_inflight.add(machine_ip)

        def worker():
            try:
                client = ThincBridgeClient(machine_ip, port=self.BRIDGE_PORT_DEFAULT, timeout=2.0)
                health = client.health()
                available = bridge_health_is_connected(health)
                detail = "" if available else "El puente respondió, pero THINC o el listener no están listos."
                self.events.put(("discovery_bridge_status", (machine_ip, available, health, detail)))
            except Exception as exc:
                self.events.put(("discovery_bridge_status", (machine_ip, False, None, str(exc))))

        threading.Thread(target=worker, name=f"bridge-discovery-{machine_ip}", daemon=True).start()

    def _start_single_machine_refresh(self, machine: dict[str, Any]):
        """Solicita /current para un torno tan pronto como se descubre."""
        machine_ip = str(machine.get("ip", ""))
        if not machine_ip or machine_ip in self.machine_data_inflight or self.closed:
            return
        self.machine_data_inflight.add(machine_ip)
        base_url = str(machine.get("base_url", f"http://{machine_ip}:{machine.get('port', 5000)}"))
        device_name = str(machine.get("device_name", ""))

        def worker():
            try:
                data = current(base_url, device_name)
                observations = data.get("observations", [])
                result = {
                    "ip": machine_ip,
                    "summary": dict(make_summary(observations)),
                    "conditions": extract_condition_summary(observations),
                    "observations": len(observations),
                    "raw": data,
                    "error": None,
                }
            except Exception as exc:
                result = {
                    "ip": machine_ip,
                    "summary": {},
                    "conditions": None,
                    "observations": 0,
                    "raw": None,
                    "error": str(exc),
                }
            self.events.put(("machine_data_one", result))

        threading.Thread(target=worker, name=f"mtconnect-current-{machine_ip}", daemon=True).start()

    def start_discovery(self):
        if self.scanning or self.closed:
            return
        self.scanning = True
        self.scan_button.configure(state="disabled")
        self.machine_list_hint_var.set("Buscando en las redes disponibles...")
        self.status_var.set("Descubrimiento iniciado: los tornos aparecerán conforme se validen.")
        self._render_machine_table()

        def on_machine_found(machine: dict[str, Any]):
            if not machine.get("is_okuma"):
                return
            machine["bridge_check_state"] = "pending"
            machine["bridge_available"] = None
            self.events.put(("discovery_found", machine))

        def worker():
            try:
                # Escaneo paralelo moderado y timeouts ajustados para LAN industrial.
                # El callback entrega cada Okuma validado sin esperar a terminar todas las redes.
                result = discover_agents(
                    max_workers=64,
                    connect_timeout=0.4,
                    request_timeout=2.0,
                    on_result=on_machine_found,
                )
                okuma_machines = [item for item in result if item.get("is_okuma")]
                self.events.put(("discovery_done", okuma_machines))
            except Exception as exc:
                self.events.put(("discovery_error", str(exc)))

        threading.Thread(target=worker, name="mtconnect-discovery", daemon=True).start()

    def start_data_refresh(self, only_missing: bool = False):
        if self.refreshing or self.closed:
            return
        if not self.machines:
            self.status_var.set("Primero detecta los tornos.")
            return
        machines = [
            machine for machine in self.machines
            if not only_missing
            or (str(machine.get("ip")) not in self.machine_data_cache
                and str(machine.get("ip")) not in self.machine_data_inflight)
        ]
        if not machines:
            return
        self.refreshing = True
        self.refresh_button.configure(state="disabled")
        self.status_var.set("Consultando datos actuales de los tornos...")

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

    def _apply_data(self, results: list[dict[str, Any]], incremental: bool = False):
        now = datetime.now().strftime("%H:%M:%S")
        for result in results:
            ip = str(result["ip"])
            result["read_time"] = now
            self.machine_data_cache[ip] = result
            self._update_machine_row(ip)
            if ip == self.selected_machine_ip:
                self._render_selected_machine_details()
            if result.get("raw") is not None:
                self.current_cache[ip] = result["raw"]

        connected = sum(1 for result in results if result["error"] is None)
        if incremental and results:
            outcome = "actualizados" if connected else "con error de lectura"
            self.status_var.set(f"Datos MTConnect {outcome} para {results[0]['ip']} · {now}.")
        else:
            self.status_var.set(f"Última actualización: {now} | {connected} de {len(results)} tornos consultados correctamente.")

    # ------------------------------------------------------------------
    # Funciones de variables comunes mediante ThincBridge HTTP
    # ------------------------------------------------------------------
    def _make_bridge_client(self) -> ThincBridgeClient:
        if not self.selected_machine_ip:
            raise ValueError("Primero selecciona un torno en la pestaña Monitoreo.")
        port_text = self.bridge_port_var.get().strip()
        try:
            port = int(port_text)
        except ValueError as exc:
            raise ValueError("El puerto del ThincBridge debe ser un número.") from exc
        if port != 5010:
            raise ValueError("La comunicación ThincBridge de esta versión utiliza el puerto 5010.")
        return ThincBridgeClient(self.selected_machine_ip, port=port)

    def _run_bridge_task(self, event_name: str, label: str, action: Callable[[], Any]):
        if not self.selected_machine_ip:
            messagebox.showwarning("ThincBridge", "Primero selecciona un torno en la pestaña Monitoreo.")
            return
        if self.bridge_busy:
            messagebox.showinfo("Operación en curso", "Espera a que termine la operación actual del ThincBridge.")
            return
        try:
            client = self._make_bridge_client()
        except ValueError as exc:
            messagebox.showwarning("ThincBridge", str(exc))
            return
        self.bridge_busy = True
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
        """Inicia una comprobación automática inmediata del puente seleccionado."""
        self._launch_automatic_bridge_check()

    def _launch_automatic_bridge_check(self) -> None:
        """Consulta /health fuera del hilo gráfico, sin bloquear operaciones de usuario."""
        ip = self.selected_machine_ip
        if not ip or self.closed or self.bridge_auto_check_inflight:
            return
        if self.bridge_busy:
            return

        self.bridge_auto_check_inflight = True
        self.bridge_auto_check_token += 1
        request_token = self.bridge_auto_check_token

        def worker():
            try:
                client = ThincBridgeClient(
                    ip,
                    port=int(self.BRIDGE_PORT_DEFAULT),
                    timeout=self.BRIDGE_HEALTH_TIMEOUT_S,
                )
                health = client.health()
                healthy = bridge_health_is_connected(health)
                if healthy:
                    self.events.put(("bridge_auto_health_ok", (ip, request_token, health)))
                else:
                    detail = (
                        "El puente respondió, pero THINC o el listener todavía no están listos. "
                        f"THINC inicializado: {health.get('initialized')}; "
                        f"listener activo: {health.get('listener_running')}."
                    )
                    self.events.put(("bridge_auto_health_error", (ip, request_token, detail)))
            except Exception as exc:
                self.events.put(("bridge_auto_health_error", (ip, request_token, str(exc))))

        threading.Thread(target=worker, name="thinc-health-monitor", daemon=True).start()

    def periodic_bridge_health(self):
        """Vigila el puente seleccionado cada diez segundos."""
        if self.closed:
            return
        self._launch_automatic_bridge_check()
        self.root.after(self.BRIDGE_POLL_INTERVAL_MS, self.periodic_bridge_health)

    def _set_bridge_unavailable(self, ip: str, detail: str) -> None:
        """Actualiza el estado y alerta una sola vez por cada episodio de desconexión."""
        if ip != self.selected_machine_ip:
            return
        self.bridge_consecutive_failures += 1
        self.bridge_last_error = detail
        self.bridge_write_enabled = False
        self.bridge_status_var.set("NO CONECTADO")
        self.bridge_status_label.configure(fg=COLORS["red"], bg=COLORS["red_bg"])
        self.bridge_info_var.set(
            f"Sin respuesta válida de ThincBridge en {ip}:5010 · "
            f"Intento consecutivo {self.bridge_consecutive_failures}/"
            f"{self.BRIDGE_FAILURES_BEFORE_ALERT}. {detail}"
        )
        machine = next((item for item in self.machines if item.get("ip") == ip), None)
        if machine:
            machine["bridge_available"] = False
            machine["bridge_check_state"] = "checked"
            machine["bridge_error"] = detail
            self._update_machine_row(ip)
        self._set_write_controls()
        self.status_var.set(f"ThincBridge sin conexión: {ip}:5010.")

        if (
            self.bridge_consecutive_failures >= self.BRIDGE_FAILURES_BEFORE_ALERT
            and not self.bridge_alert_shown
        ):
            self.bridge_alert_shown = True
            messagebox.showerror(
                "ThincBridge sin conexión",
                f"No se pudo establecer comunicación con el puente del torno {ip} "
                f"durante {self.BRIDGE_FAILURES_BEFORE_ALERT} comprobaciones consecutivas "
                "(aproximadamente 20–30 segundos, según el tiempo de respuesta de la red).\n\n"
                "Verifica que el torno esté encendido, que ThincBridge esté iniciado en TSS "
                "y que la red permita el puerto TCP 5010. La aplicación continuará "
                "comprobando automáticamente y avisará cuando se recupere la conexión.\n\n"
                f"Detalle: {detail}"
            )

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
        if not self.bridge_write_enabled:
            messagebox.showwarning("Modificar variable", "La escritura no está habilitada por el estado actual del ThincBridge.")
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
        initialized = health.get("initialized") is True
        listener = health.get("listener_running") is True
        connected = bridge_health_is_connected(health)
        if connected:
            # Una respuesta válida cierra cualquier episodio previo de desconexión.
            self.bridge_consecutive_failures = 0
            self.bridge_alert_shown = False
            self.bridge_last_error = ""
        self.bridge_write_enabled = (
            connected
            and health.get("write_enabled") is True
            and health.get("read_only") is False
        )
        if connected:
            self.bridge_status_var.set("CONECTADO")
            self.bridge_status_label.configure(fg=COLORS["green"], bg=COLORS["green_bg"])
        else:
            self.bridge_status_var.set("NO LISTO")
            self.bridge_status_label.configure(fg=COLORS["red"], bg=COLORS["red_bg"])
        mode = "ESCRITURA HABILITADA" if self.bridge_write_enabled else "SOLO LECTURA / ESCRITURA BLOQUEADA"
        self.bridge_info_var.set(
            f"Servicio: {health.get('service', 'ThincBridge')} · "
            f"THINC inicializado: {'Sí' if initialized else 'No'} · "
            f"Listener: {'Activo' if listener else 'Inactivo'} · "
            f"Capacidad THINC: {self.bridge_variable_count or 'No indicada'} · {mode}"
        )
        if self.selected_machine_ip:
            machine = next((item for item in self.machines if item.get("ip") == self.selected_machine_ip), None)
            if machine:
                machine["bridge_available"] = connected
                machine["bridge_check_state"] = "checked"
                machine["bridge_health"] = health
                self._update_machine_row(self.selected_machine_ip)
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
            row_tag = "odd" if len(self.published_cache) % 2 else "even"
            self.variables_table.insert("", "end", values=(f"CV{index}", f"{value:.12g}"), tags=(row_tag,))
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
                if event == "discovery_found":
                    machine = dict(payload)
                    machine_ip = str(machine.get("ip", ""))
                    if not machine_ip:
                        continue
                    existing = next((item for item in self.machines if item.get("ip") == machine_ip), None)
                    if existing:
                        existing.update(machine)
                    else:
                        self.machines.append(machine)
                    self._render_machine_table()
                    self.status_var.set(f"Detectados {len(self.machines)} tornos Okuma; continúa la búsqueda en las demás redes...")
                    self._start_discovery_bridge_check(machine_ip)
                    self._start_single_machine_refresh(machine)
                elif event == "machine_data_one":
                    self.machine_data_inflight.discard(str(payload.get("ip", "")))
                    self._apply_data([payload], incremental=True)
                elif event == "discovery_bridge_status":
                    machine_ip, available, health, detail = payload
                    self.discovery_bridge_inflight.discard(machine_ip)
                    machine = next((item for item in self.machines if item.get("ip") == machine_ip), None)
                    if machine:
                        machine["bridge_available"] = bool(available)
                        machine["bridge_check_state"] = "checked"
                        machine["bridge_health"] = health
                        machine["bridge_error"] = detail
                        self._update_machine_row(machine_ip)
                        if machine_ip == self.selected_machine_ip and health is not None:
                            # La supervisión seleccionada conserva su propio token y alertas.
                            self._show_bridge_health(health)
                elif event == "discovery_done":
                    self.scanning = False
                    self.scan_button.configure(state="normal")
                    previous_identity = self.selected_machine_identity
                    previous_ip = self.selected_machine_ip
                    existing_by_ip = {str(item.get("ip")): item for item in self.machines}
                    reconciled = []
                    for item in payload:
                        machine = dict(item)
                        old = existing_by_ip.get(str(machine.get("ip")))
                        if old:
                            for key in ("bridge_available", "bridge_check_state", "bridge_health", "bridge_error"):
                                if key in old:
                                    machine[key] = old[key]
                        else:
                            machine.setdefault("bridge_available", None)
                            machine.setdefault("bridge_check_state", "unchecked")
                        reconciled.append(machine)
                    self.machines = reconciled
                    active_ips = {str(item.get("ip")) for item in self.machines}
                    self.machine_data_cache = {ip: data for ip, data in self.machine_data_cache.items() if ip in active_ips}
                    self.current_cache = {ip: data for ip, data in self.current_cache.items() if ip in active_ips}

                    # Conserva la selección por identidad o IP; nunca selecciona otro torno automáticamente.
                    selected = None
                    if previous_identity:
                        selected = next((item for item in self.machines if item.get("identity_key") == previous_identity), None)
                    if selected is None and previous_ip and (not previous_identity or previous_identity.startswith("ip:")):
                        selected = next((item for item in self.machines if item.get("ip") == previous_ip), None)
                    selection_route_changed = False
                    if selected:
                        new_selected_ip = str(selected["ip"])
                        selection_route_changed = previous_ip != new_selected_ip
                        if previous_ip and previous_ip != new_selected_ip:
                            self.variable_original_value = None
                            self.variable_original_index = None
                            self.variable_last_value = None
                            self.variable_last_index = None
                            self.bridge_variable_count = 0
                            self.bridge_write_enabled = False
                            self.variable_current_value_var.set("—")
                            self.variable_source_var.set("La dirección de red del torno cambió. Consulta nuevamente la variable.")
                            self._set_write_controls()
                            self.bridge_consecutive_failures = 0
                            self.bridge_alert_shown = False
                            self.bridge_auto_check_token += 1
                            self.bridge_auto_check_inflight = False
                        self.selected_machine_ip = new_selected_ip
                        self.bridge_ip_var.set(self.selected_machine_ip)
                        self.selected_machine_label.set(f'{selected.get("device_name") or "Torno Okuma"} · {self.selected_machine_ip}')
                        self.selected_machine_identity = str(selected.get("identity_key") or previous_identity or "")
                    elif previous_ip:
                        self.selected_machine_ip = None
                        self.selected_machine_identity = None
                        self.bridge_ip_var.set("")
                        self.selected_machine_label.set("El torno seleccionado ya no está disponible")
                        self.bridge_status_var.set("SIN TORNO SELECCIONADO")
                        self.bridge_status_label.configure(fg=COLORS["muted"], bg=COLORS["gray_bg"])
                        self.bridge_info_var.set("Selecciona un torno detectado para iniciar la supervisión automática de ThincBridge.")
                        self.bridge_consecutive_failures = 0
                        self.bridge_alert_shown = False
                        self.bridge_auto_check_token += 1
                        self.bridge_auto_check_inflight = False
                        self.variable_original_value = None
                        self.variable_original_index = None
                        self.variable_last_value = None
                        self.variable_last_index = None
                        self.bridge_variable_count = 0
                        self.bridge_write_enabled = False
                        self.variable_current_value_var.set("—")
                        self.variable_source_var.set("Selecciona un torno detectado para consultar variables comunes.")
                        self._set_write_controls()

                    self._render_machine_table()
                    self._render_selected_machine_details()
                    bridge_count = sum(1 for item in self.machines if item.get("bridge_available") is True)
                    self.status_var.set(
                        f"Detección terminada: {len(self.machines)} tornos Okuma; "
                        f"{bridge_count} ThincBridge disponibles. Selecciona un equipo para operar."
                    )
                    if self.machines:
                        self.start_data_refresh(only_missing=True)
                    if selected and selection_route_changed:
                        self.bridge_status_var.set("COMPROBANDO")
                        self.bridge_status_label.configure(fg=COLORS["amber"], bg=COLORS["amber_bg"])
                        self.check_bridge()
                elif event == "discovery_error":
                    self.scanning = False
                    self.scan_button.configure(state="normal")
                    self.machine_list_hint_var.set("La detección terminó con un error")
                    self._render_machine_table()
                    self.status_var.set(f"Error de detección: {payload}")
                elif event == "data_done":
                    self.refreshing = False
                    self.refresh_button.configure(state="normal")
                    self._apply_data(payload)
                elif event == "bridge_auto_health_ok":
                    ip, request_token, health = payload
                    if request_token != self.bridge_auto_check_token:
                        continue
                    self.bridge_auto_check_inflight = False
                    if ip == self.selected_machine_ip:
                        self._show_bridge_health(health)
                        self.status_var.set("ThincBridge conectado; supervisión automática activa.")
                elif event == "bridge_auto_health_error":
                    ip, request_token, detail = payload
                    if request_token != self.bridge_auto_check_token:
                        continue
                    self.bridge_auto_check_inflight = False
                    if ip == self.selected_machine_ip:
                        self._set_bridge_unavailable(ip, detail)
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
                    detail_lower = detail.lower()
                    connection_error = any(token in detail_lower for token in (
                        "no se pudo conectar", "connection refused", "timed out",
                        "timeout", "network is unreachable", "http 5",
                    ))
                    if connection_error and self.selected_machine_ip:
                        self._set_bridge_unavailable(self.selected_machine_ip, detail)
                    else:
                        self.bridge_status_var.set("OPERACIÓN RECHAZADA")
                        self.bridge_status_label.configure(fg=COLORS["amber"], bg=COLORS["amber_bg"])
                        self.bridge_info_var.set(detail)
                    self.status_var.set(f"{label}: {detail}")
        except queue.Empty:
            pass
        self.root.after(150, self._process_events)

    def _finish_bridge_task(self):
        self.bridge_busy = False
        self.bridge_refresh_button.configure(state="normal")
        self.read_variable_button.configure(state="normal")
        self._set_write_controls()

    def select_machine(self, machine_ip: str) -> None:
        """Selecciona el equipo para operaciones THINC y descarta referencias previas."""
        if self.bridge_busy:
            messagebox.showinfo(
                "Operación en curso",
                "No cambies de torno mientras hay una operación THINC en curso.",
            )
            return

        machine = next((item for item in self.machines if item.get("ip") == machine_ip), None)
        if machine is None:
            messagebox.showwarning("Selección de torno", "El equipo ya no aparece en la lista de detección. Actualiza los tornos.")
            return

        self.selected_machine_ip = str(machine["ip"])
        self.selected_machine_identity = str(machine.get("identity_key") or machine.get("device_name") or machine_ip)
        self.bridge_ip_var.set(self.selected_machine_ip)
        self.selected_machine_label.set(
            f'{machine.get("device_name") or "Torno Okuma"} · {self.selected_machine_ip}'
        )

        # Nunca reutilizar el valor original/último de otra máquina.
        self.variable_original_value = None
        self.variable_original_index = None
        self.variable_last_value = None
        self.variable_last_index = None
        self.variable_current_value_var.set("—")
        self.variable_source_var.set("Torno cambiado. Consulta nuevamente la variable seleccionada.")
        self.bridge_variable_count = 0
        self.bridge_write_enabled = False
        self.bridge_consecutive_failures = 0
        self.bridge_alert_shown = False
        self.bridge_last_error = ""
        self.bridge_auto_check_token += 1
        self.bridge_auto_check_inflight = False
        self.bridge_status_var.set("COMPROBANDO PUENTE")
        self.bridge_status_label.configure(fg=COLORS["amber"], bg=COLORS["amber_bg"])
        self.bridge_info_var.set(f'Comprobando {machine.get("ip")}:5010...')
        self.published_cache.clear()
        for row in self.variables_table.get_children():
            self.variables_table.delete(row)
        self._set_write_controls()
        self._render_machine_table()
        self._render_selected_machine_details()
        self.check_bridge()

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
