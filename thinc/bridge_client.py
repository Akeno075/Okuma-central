from __future__ import annotations

import base64
import csv
import json
import math
import os
import queue
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .policy import POLICY_PATH, confirmation_phrase, load_write_policy, validate_write_permission


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = PROJECT_ROOT / "logs"
CONNECTION_PATH = DATA_DIR / "thinc_connection.json"
AUDIT_PATH = LOG_DIR / "common_variable_writes.csv"

DEFAULT_CONNECTION = {
    "endpoint": "Microsoft.PowerShell32",
    "authentication": "Negotiate",
}


class ThincBridgeError(RuntimeError):
    """Error de conexión, inicialización u operación THINC remota."""


_REMOTE_HANDLER = r'''
param([string]$RequestJson)
$ErrorActionPreference = 'Stop'

$THINC_GUI_HOST_SOURCE = @'
using System;
using System.Threading;
using System.Windows.Forms;
using Okuma.CLDATAPI.DataAPI;
using Okuma.CLDATAPI.Enumerations;

public sealed class OkumaThincGuiHost
{
    private Thread _uiThread;
    private Form _form;
    private CMachine _machine;
    private CVariables _variables;
    private Exception _startupException;
    private readonly ManualResetEvent _ready = new ManualResetEvent(false);
    private bool _started;

    public void Start()
    {
        if (_started) return;
        _started = true;
        _uiThread = new Thread(new ThreadStart(RunUi));
        _uiThread.Name = "Okuma THINC GUI Thread";
        _uiThread.IsBackground = true;
        _uiThread.SetApartmentState(ApartmentState.STA);
        _uiThread.Start();
        if (!_ready.WaitOne(TimeSpan.FromSeconds(60)))
            throw new TimeoutException("No se completó la inicialización de THINC en el hilo GUI.");
        if (_startupException != null)
            throw new InvalidOperationException("CMachine.Init falló: " + _startupException.Message, _startupException);
    }

    private void RunUi()
    {
        try
        {
            Application.EnableVisualStyles();
            _form = new Form();
            _form.Text = "OKUMA THINC API Host";
            _form.ShowInTaskbar = false;
            _form.ShowIcon = false;
            _form.FormBorderStyle = FormBorderStyle.FixedToolWindow;
            _form.WindowState = FormWindowState.Minimized;
            _form.Opacity = 0;
            _form.Load += delegate(object sender, EventArgs args)
            {
                try
                {
                    _machine = new CMachine();
                    _machine.Init();
                    _variables = new CVariables();
                }
                catch (Exception ex)
                {
                    _startupException = ex;
                    _ready.Set();
                    _form.Close();
                }
            };
            _form.Shown += delegate(object sender, EventArgs args)
            {
                _form.Hide();
                if (_startupException == null) _ready.Set();
            };
            Application.Run(_form);
        }
        catch (Exception ex)
        {
            _startupException = ex;
            _ready.Set();
        }
    }

    private T OnUi<T>(Func<T> operation)
    {
        if (_form == null || _form.IsDisposed)
            throw new InvalidOperationException("El hilo GUI de THINC no está disponible.");
        return (T)_form.Invoke(operation);
    }

    public int Count(string subsystem)
    {
        return OnUi<int>(delegate
        {
            _variables.SetSubSystem((SubSystemEnum)Enum.Parse(typeof(SubSystemEnum), subsystem, true));
            return _variables.GetCommonVariableCount();
        });
    }

    public double Read(int index, string subsystem)
    {
        return OnUi<double>(delegate
        {
            _variables.SetSubSystem((SubSystemEnum)Enum.Parse(typeof(SubSystemEnum), subsystem, true));
            int count = _variables.GetCommonVariableCount();
            if (index < 1 || index > count)
                throw new ArgumentOutOfRangeException("index", "Índice fuera del rango 1.." + count + ".");
            return _variables.GetCommonVariableValue(index);
        });
    }

    public double Write(int index, string subsystem, double newValue, double expectedOldValue)
    {
        return OnUi<double>(delegate
        {
            if (Double.IsNaN(newValue) || Double.IsInfinity(newValue))
                throw new ArgumentException("El valor nuevo debe ser finito.");
            _variables.SetSubSystem((SubSystemEnum)Enum.Parse(typeof(SubSystemEnum), subsystem, true));
            int count = _variables.GetCommonVariableCount();
            if (index < 1 || index > count)
                throw new ArgumentOutOfRangeException("index", "Índice fuera del rango 1.." + count + ".");
            double oldValue = _variables.GetCommonVariableValue(index);
            if (Math.Abs(oldValue - expectedOldValue) > 0.0000001)
                throw new InvalidOperationException("La variable cambió desde la lectura previa. Se canceló la escritura.");
            _variables.SetCommonVariableValue(index, newValue);
            return _variables.GetCommonVariableValue(index);
        });
    }

    public void Shutdown()
    {
        if (_form != null && !_form.IsDisposed)
        {
            try
            {
                _form.Invoke(new MethodInvoker(delegate
                {
                    try { if (_machine != null) _machine.Close(); }
                    finally { _form.Close(); }
                }));
            }
            catch { }
        }
        if (_uiThread != null && _uiThread.IsAlive) _uiThread.Join(5000);
        _variables = null;
        _machine = null;
        _form = null;
    }
}
'@

function Get-Response([string]$Id, [bool]$Ok, $Result, $ErrorObject) {
    if ($Ok) { return @{ id = $Id; ok = $true; result = $Result } }
    return @{ id = $Id; ok = $false; error = $ErrorObject }
}

try {
    $request = ConvertFrom-Json -InputObject $RequestJson
    $id = [string]$request.id
    $op = ([string]$request.op).Trim().ToLowerInvariant()
    switch ($op) {
        'ping' {
            $loaded = $null; $version = $null; $location = $null; $loadError = $null
            try {
                $assembly = [System.Reflection.Assembly]::Load('Okuma.CLDATAPI, Version=3.3.1.0, Culture=neutral, PublicKeyToken=b1995dacb00ab534')
                $loaded = $assembly.GetName().Name
                $version = $assembly.GetName().Version.ToString()
                $location = $assembly.Location
            } catch { $loadError = $_.Exception.Message }
            return Get-Response $id $true @{
                computer = $env:COMPUTERNAME
                architecture = $(if ([IntPtr]::Size -eq 4) { 'x86' } else { 'x64' })
                apartment = [System.Threading.Thread]::CurrentThread.GetApartmentState().ToString()
                powershell = $PSVersionTable.PSVersion.ToString()
                api_assembly = $loaded
                api_version = $version
                api_location = $location
                api_load_error = $loadError
                thinc_initialized = ($null -ne $global:OkumaThincGuiHost)
                init_method = 'WinForms GUI thread STA'
            } $null
        }

        'initialize' {
            if ($null -ne $global:OkumaThincGuiHost) {
                return Get-Response $id $true @{ initialized = $true; already_initialized = $true; api_version = '3.3.1.0'; gui_thread = $true } $null
            }
            if ($global:OkumaThincInitAttempted) {
                throw 'Ya se intentó CMachine.Init en esta sesión. Cierra la conexión THINC y vuelve a conectarte antes de reintentar.'
            }
            if ([IntPtr]::Size -ne 4) { throw 'El endpoint remoto no es x86. Se requiere Microsoft.PowerShell32.' }
            $global:OkumaThincInitAttempted = $true
            $assembly = [System.Reflection.Assembly]::Load('Okuma.CLDATAPI, Version=3.3.1.0, Culture=neutral, PublicKeyToken=b1995dacb00ab534')
            $winforms = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\System.Windows.Forms.dll'
            $drawing = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\System.Drawing.dll'
            $core = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\System.Core.dll'
            if (-not (Test-Path $winforms)) { throw "No se encontró System.Windows.Forms.dll: $winforms" }
            if (-not ('OkumaThincGuiHost' -as [type])) {
                Add-Type -TypeDefinition $THINC_GUI_HOST_SOURCE -ReferencedAssemblies @($assembly.Location, $winforms, $drawing, $core) -ErrorAction Stop
            }
            $global:OkumaThincGuiHost = New-Object OkumaThincGuiHost
            try {
                $global:OkumaThincGuiHost.Start()
            } catch {
                $global:OkumaThincGuiHost = $null
                throw
            }
            return Get-Response $id $true @{
                initialized = $true
                api_version = $assembly.GetName().Version.ToString()
                architecture = 'x86'
                gui_thread = $true
                apartment = 'STA'
                message = 'CMachine.Init se ejecutó en un hilo GUI STA con message loop. No se modificó ninguna variable.'
            } $null
        }

        'variables.count' {
            if ($null -eq $global:OkumaThincGuiHost) { throw 'THINC no está inicializado.' }
            $subsystem = ([string]$request.subsystem).ToUpperInvariant()
            $count = $global:OkumaThincGuiHost.Count($subsystem)
            return Get-Response $id $true @{ subsystem = $subsystem; count = $count } $null
        }

        'variables.read' {
            if ($null -eq $global:OkumaThincGuiHost) { throw 'THINC no está inicializado.' }
            $subsystem = ([string]$request.subsystem).ToUpperInvariant()
            $index = [int]$request.index
            $count = $global:OkumaThincGuiHost.Count($subsystem)
            if ($index -lt 1 -or $index -gt $count) { throw "CV$index fuera del rango 1..$count en $subsystem." }
            $value = $global:OkumaThincGuiHost.Read($index, $subsystem)
            return Get-Response $id $true @{ subsystem = $subsystem; index = $index; value = $value; count = $count } $null
        }

        'variables.write' {
            if ($null -eq $global:OkumaThincGuiHost) { throw 'THINC no está inicializado.' }
            if ($request.confirmed -ne $true) { throw 'Falta la confirmación explícita de escritura.' }
            $machineIp = ([string]$request.machine_ip).Trim()
            $subsystem = ([string]$request.subsystem).ToUpperInvariant()
            $index = [int]$request.index
            $newValue = [double]::Parse([string]$request.value, [Globalization.CultureInfo]::InvariantCulture)
            $expectedOld = [double]::Parse([string]$request.expected_old_value, [Globalization.CultureInfo]::InvariantCulture)
            $confirmation = [string]$request.confirmation
            $expectedPhrase = "ESCRIBIR $machineIp $subsystem CV$index"
            if ($confirmation -cne $expectedPhrase) { throw 'La frase de confirmación no coincide.' }
            if ([double]::IsNaN($newValue) -or [double]::IsInfinity($newValue)) { throw 'El valor nuevo debe ser finito.' }
            if ([double]::IsNaN($expectedOld) -or [double]::IsInfinity($expectedOld)) { throw 'El valor previo no es válido.' }

            $policy = ConvertFrom-Json -InputObject ([string]$request.policy_json)
            if ($null -eq $policy -or $policy.enabled -ne $true) { throw 'La política de escritura está deshabilitada.' }
            if (-not [string]::Equals([string]$policy.machine_ip, $machineIp, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'La IP no coincide con la política autorizada.' }
            if (-not [string]::Equals([string]$policy.subsystem, $subsystem, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'El subsistema no coincide con la política autorizada.' }
            $authorized = $false
            foreach ($rule in @($policy.rules)) {
                if ($null -eq $rule -or $rule.enabled -ne $true) { continue }
                if ([int]$rule.index -ne $index) { continue }
                $minimum = [double]$rule.min; $maximum = [double]$rule.max
                if ([double]::IsNaN($minimum) -or [double]::IsInfinity($minimum) -or [double]::IsNaN($maximum) -or [double]::IsInfinity($maximum)) { throw 'Los límites configurados no son finitos.' }
                if ($minimum -gt $maximum) { throw 'El mínimo de la regla supera al máximo.' }
                if ($newValue -lt $minimum -or $newValue -gt $maximum) { throw "Valor fuera del rango autorizado $minimum..$maximum." }
                if ([string]::IsNullOrWhiteSpace([string]$rule.reason)) { throw 'La regla necesita una justificación.' }
                $authorized = $true; break
            }
            if (-not $authorized) { throw "CV$index no está autorizada en la política." }

            $count = $global:OkumaThincGuiHost.Count($subsystem)
            if ($index -lt 1 -or $index -gt $count) { throw "CV$index fuera del rango 1..$count en $subsystem." }
            $oldValue = [double]$global:OkumaThincGuiHost.Read($index, $subsystem)
            if ([math]::Abs($oldValue - $expectedOld) -gt 0.0000001) { throw "CV$index cambió desde la lectura previa (antes=$expectedOld; ahora=$oldValue). Se canceló la escritura." }
            $readBack = [double]$global:OkumaThincGuiHost.Write($index, $subsystem, $newValue, $expectedOld)
            $verified = ([math]::Abs($newValue - $readBack) -le 0.0000001)
            return Get-Response $id $true @{
                machine_ip = $machineIp; subsystem = $subsystem; index = $index
                old_value = $oldValue; requested_value = $newValue
                read_back = $readBack; verified = $verified
            } $null
        }

        'close' {
            if ($null -ne $global:OkumaThincGuiHost) { $global:OkumaThincGuiHost.Shutdown() }
            $global:OkumaThincGuiHost = $null
            return Get-Response $id $true @{ closed = $true } $null
        }

        default { throw "Operación no reconocida: $op" }
    }
} catch {
    $err = @{ type = $_.Exception.GetType().FullName; message = $_.Exception.Message; detail = $_.ScriptStackTrace }
    return Get-Response $id $false $null $err
}
'''


_HOST_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$InformationPreference = 'SilentlyContinue'
$computer = $env:OKUMA_THINC_HOST
$endpoint = $env:OKUMA_THINC_ENDPOINT
$authentication = $env:OKUMA_THINC_AUTH
$script:session = $null
$script:remoteHandler = __REMOTE_HANDLER__

while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ([string]::IsNullOrWhiteSpace($line)) { continue }
    $requestId = $null
    try {
        $request = ConvertFrom-Json -InputObject $line
        $requestId = [string]$request.id
        if ($null -eq $script:session) {
            $script:session = New-PSSession -ComputerName $computer -ConfigurationName $endpoint -Authentication $authentication -ErrorAction Stop -SessionOption (New-PSSessionOption -OpenTimeout 15000 -OperationTimeout 60000)
        }
        $remoteResponse = Invoke-Command -Session $script:session -ScriptBlock $script:remoteHandler -ArgumentList $line -ErrorAction Stop
        if ($remoteResponse -is [array]) { $remoteResponse = $remoteResponse[-1] }
        $json = ConvertTo-Json -InputObject $remoteResponse -Compress -Depth 20
        [Console]::Out.WriteLine($json)
        [Console]::Out.Flush()
        if ([string]$request.op -eq 'close') {
            if ($null -ne $script:session) { Remove-PSSession -Session $script:session -ErrorAction SilentlyContinue; $script:session = $null }
            break
        }
    } catch {
        $response = @{ id = $requestId; ok = $false; error = @{ type = $_.Exception.GetType().FullName; message = $_.Exception.Message; detail = $_.ScriptStackTrace } }
        [Console]::Out.WriteLine((ConvertTo-Json -InputObject $response -Compress -Depth 10))
        [Console]::Out.Flush()
    }
}
if ($null -ne $script:session) { Remove-PSSession -Session $script:session -ErrorAction SilentlyContinue }
'''


class ThincBridgeClient:
    """Puente persistente a THINC mediante PowerShell Remoting x86 del CNC.

    Usa la identidad de Windows actual del usuario. No almacena contraseñas.
    La sesión remota se mantiene viva mientras se utiliza el cliente.
    """

    def __init__(self, host: str, timeout: float = 30.0):
        self.host = str(host).strip()
        if not self.host:
            raise ValueError("Se requiere la IP o nombre del torno.")
        if timeout <= 0:
            raise ValueError("El timeout debe ser positivo.")
        self.timeout = float(timeout)
        self.process: subprocess.Popen[str] | None = None
        self.responses: queue.Queue[str | None] = queue.Queue()
        self.lock = threading.Lock()
        self.reader: threading.Thread | None = None
        self.initialized = False
        self.remote_info: dict[str, Any] = {}
        self.connection = dict(DEFAULT_CONNECTION)
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._load_connection_settings()

    def _load_connection_settings(self) -> None:
        if not CONNECTION_PATH.exists():
            CONNECTION_PATH.write_text(
                json.dumps(DEFAULT_CONNECTION, indent=4, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            return
        try:
            config = json.loads(CONNECTION_PATH.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ThincBridgeError(f"No se pudo leer {CONNECTION_PATH}: {exc}") from exc
        if not isinstance(config, dict):
            raise ThincBridgeError("thinc_connection.json debe contener un objeto JSON.")
        endpoint = str(config.get("endpoint", DEFAULT_CONNECTION["endpoint"])).strip()
        authentication = str(config.get("authentication", DEFAULT_CONNECTION["authentication"])).strip()
        if endpoint != "Microsoft.PowerShell32":
            raise ThincBridgeError("El endpoint debe ser Microsoft.PowerShell32 para cargar la API x86.")
        if authentication not in {"Negotiate", "Kerberos", "Default"}:
            raise ThincBridgeError("Autenticación no admitida. Usa Negotiate, Kerberos o Default.")
        self.connection = {"endpoint": endpoint, "authentication": authentication}

    @staticmethod
    def _powershell_path() -> str:
        candidates = [
            shutil.which("powershell.exe"),
            os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), r"System32\WindowsPowerShell\v1.0\powershell.exe"),
        ]
        for path in candidates:
            if path and Path(path).is_file():
                return path
        raise ThincBridgeError("No se encontró Windows PowerShell 5.1.")

    def start(self) -> dict[str, Any]:
        if os.name != "nt":
            raise ThincBridgeError("La conexión remota THINC requiere Windows en la laptop.")
        if self.process is not None and self.process.poll() is None:
            return self.ping()

        powershell = self._powershell_path()
        script = _HOST_SCRIPT.replace("__REMOTE_HANDLER__", "{\n" + _REMOTE_HANDLER + "\n}")
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        environment = os.environ.copy()
        environment["OKUMA_THINC_HOST"] = self.host
        environment["OKUMA_THINC_ENDPOINT"] = self.connection["endpoint"]
        environment["OKUMA_THINC_AUTH"] = self.connection["authentication"]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.responses = queue.Queue()
        self.process = subprocess.Popen(
            [powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=environment,
            creationflags=flags,
        )
        self.reader = threading.Thread(target=self._read_stdout, name="thinc-remote-output", daemon=True)
        self.reader.start()
        # stderr se drena en otro hilo para evitar que el pipe se llene.
        threading.Thread(target=self._drain_stderr, name="thinc-remote-errors", daemon=True).start()
        info = self.ping()
        self.remote_info = info
        return info

    def _read_stdout(self) -> None:
        process = self.process
        if process is None or process.stdout is None:
            self.responses.put(None)
            return
        try:
            for line in process.stdout:
                line = line.strip()
                if line:
                    self.responses.put(line)
        finally:
            self.responses.put(None)

    def _drain_stderr(self) -> None:
        process = self.process
        if process is None or process.stderr is None:
            return
        try:
            for _line in process.stderr:
                # No se guardan credenciales; se descarta la salida diagnóstica de PowerShell.
                pass
        except (OSError, ValueError):
            pass

    def _request(self, operation: str, payload: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        process = self.process
        if process is None or process.poll() is not None:
            raise ThincBridgeError("La conexión THINC no está iniciada. Ejecuta start().")
        data = dict(payload or {})
        if "id" in data or "op" in data:
            raise ValueError("El payload no puede contener id ni op.")
        request_id = str(uuid.uuid4())
        data.update({"id": request_id, "op": operation})
        wait = self.timeout if timeout is None else float(timeout)
        with self.lock:
            process = self.process
            if process is None or process.poll() is not None or process.stdin is None:
                raise ThincBridgeError("El proceso de conexión THINC terminó.")
            try:
                process.stdin.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n")
                process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise ThincBridgeError(f"No se pudo enviar la solicitud THINC: {exc}") from exc
            deadline = time.monotonic() + wait
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ThincBridgeError(f"Tiempo agotado esperando {operation}.")
                try:
                    line = self.responses.get(timeout=remaining)
                except queue.Empty as exc:
                    raise ThincBridgeError(f"Tiempo agotado esperando {operation}.") from exc
                if line is None:
                    raise ThincBridgeError("La sesión PowerShell terminó inesperadamente.")
                try:
                    response = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(response, dict) or response.get("id") != request_id:
                    continue
                if response.get("ok") is not True:
                    error = response.get("error") or {}
                    message = str(error.get("message", "Error remoto THINC desconocido"))
                    detail = str(error.get("detail", "")).strip()
                    if detail:
                        message += "\n" + detail
                    raise ThincBridgeError(message)
                result = response.get("result") or {}
                if not isinstance(result, dict):
                    raise ThincBridgeError("La respuesta THINC no contiene un objeto result válido.")
                return result

    def ping(self) -> dict[str, Any]:
        result = self._request("ping", timeout=max(self.timeout, 25.0))
        self.remote_info = result
        return result

    def initialize(self) -> dict[str, Any]:
        result = self._request("initialize", timeout=60.0)
        self.initialized = bool(result.get("initialized"))
        return result

    def get_common_variable_count(self, subsystem: str = "NC_AL") -> int:
        self._ensure_initialized()
        result = self._request("variables.count", {"subsystem": subsystem.upper()})
        return int(result["count"])

    @staticmethod
    def _validate_index(index: int) -> int:
        if isinstance(index, bool) or not isinstance(index, int) or index < 1:
            raise ValueError("El índice de variable debe ser un entero positivo.")
        return index

    def read_common_variable(self, index: int, subsystem: str = "NC_AL") -> dict[str, Any]:
        self._ensure_initialized()
        index = self._validate_index(index)
        return self._request("variables.read", {"subsystem": subsystem.upper(), "index": index})

    def write_common_variable(
        self,
        index: int,
        value: float,
        *,
        machine_ip: str,
        subsystem: str = "NC_AL",
        expected_old_value: float,
        confirmation: str,
    ) -> dict[str, Any]:
        self._ensure_initialized()
        index = self._validate_index(index)
        policy = load_write_policy(POLICY_PATH)
        validate_write_permission(policy, machine_ip, subsystem, index, float(value))
        expected = confirmation_phrase(machine_ip, subsystem, index)
        if confirmation != expected:
            raise PermissionError(f"La confirmación debe ser exactamente: {expected}")
        old = float(expected_old_value)
        new = float(value)
        if not math.isfinite(old) or not math.isfinite(new):
            raise ValueError("Los valores anterior y nuevo deben ser números finitos.")
        result = self._request("variables.write", {
            "machine_ip": machine_ip,
            "subsystem": subsystem.upper(),
            "index": index,
            "value": format(new, ".17g"),
            "expected_old_value": format(old, ".17g"),
            "confirmed": True,
            "confirmation": confirmation,
            "policy_json": json.dumps(policy, ensure_ascii=False, allow_nan=False),
        }, timeout=45.0)
        self._append_audit(machine_ip, subsystem.upper(), index, old, new, result)
        if not result.get("verified"):
            raise ThincBridgeError(
                f"THINC recibió la escritura, pero la verificación no coincide. Lectura posterior: {result.get('read_back')}"
            )
        return result

    def _ensure_initialized(self) -> None:
        if not self.initialized:
            raise ThincBridgeError("Primero conecta e inicializa THINC en el torno.")

    @staticmethod
    def _append_audit(machine_ip: str, subsystem: str, index: int, old: float, new: float, result: dict[str, Any]) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        write_header = not AUDIT_PATH.exists()
        with AUDIT_PATH.open("a", newline="", encoding="utf-8-sig") as stream:
            writer = csv.writer(stream)
            if write_header:
                writer.writerow(["fecha_hora", "usuario_windows", "ip_torno", "subsystem", "variable", "valor_anterior", "valor_solicitado", "valor_leido_despues", "verificado"])
            writer.writerow([
                datetime.now().astimezone().isoformat(timespec="seconds"),
                os.environ.get("USERNAME", ""), machine_ip, subsystem, f"CV{index}",
                format(old, ".17g"), format(new, ".17g"),
                result.get("read_back", ""), bool(result.get("verified")),
            ])

    def close(self) -> None:
        process = self.process
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    self._request("close", timeout=5.0)
                except Exception:
                    pass
        finally:
            if process.poll() is None:
                try:
                    if process.stdin:
                        process.stdin.close()
                    process.terminate()
                    process.wait(timeout=3)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            self.process = None
            self.initialized = False
