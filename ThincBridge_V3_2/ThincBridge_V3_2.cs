using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using System.Xml;
using Okuma.CLDATAPI.DataAPI;
using Okuma.CLDATAPI.Enumerations;

namespace OkumaThincBridge
{
    internal static class Program
    {
        [DataContract]
        private sealed class CommonVariableWriteRequest
        {
            [DataMember(Name = "index", IsRequired = true)]
            public int Index;

            [DataMember(Name = "value", IsRequired = true)]
            public double Value;

            // Compare-and-set: evita escribir si el valor cambió desde que
            // Python consultó la variable.
            [DataMember(Name = "expected_old_value", IsRequired = true)]
            public double ExpectedOldValue;

            [DataMember(Name = "confirm", IsRequired = true)]
            public bool Confirm;
        }

        private sealed class CommonVariableWriteResult
        {
            public int Index;
            public double OldValue;
            public double RequestedValue;
            public double VerifiedValue;
            public bool PreconditionMatched;
            public bool WriteApplied;
            public bool Verified;
        }
        // Red actual confirmada en las pruebas:
        // CNC  = 192.168.214.23
        // LAPTOP autorizada = 192.168.214.100
        private const string BindAddress = "192.168.214.23";
        private const string AllowedClientAddress = "192.168.214.100";
        private const int Port = 5010; // Reemplaza V2 y conserva el puerto configurado en Python.

        // El rango se obtiene de MTConnect en cada solicitud de lectura.
        // No se fija un numero de variables en el codigo.
        private const string MtConnectCurrentUrl = "http://127.0.0.1:5000/current";
        private const int MtConnectTimeoutMs = 5000;
        private const int MaximumMtConnectResponseBytes = 2 * 1024 * 1024;
        private const int StaReadTimeoutMs = 15000;
        private const int MaximumWriteBodyBytes = 4096;
        // Escritura habilitada cuando THINC y el listener estan inicializados.
        // Cada POST sigue limitado por IP y exige confirmacion y valor anterior esperado.
        private const string PreferredCommonVariableName = "p1CommonVariable";
        private const string PreferredCommonVariableDataItemId = "Lp1CommonVariable";

        private static Control _staDispatcher;
        private static CMachine _machine;
        private static CVariables _variables;
        private static volatile bool _initialized;
        private static volatile bool _listenerRunning;
        private static volatile string _initializationError;
        private static volatile string _listenerError;
        private static int _commonVariableCount;
        private static TcpListener _listener;
        private static readonly object LogLock = new object();
        private static readonly object RangeLogLock = new object();
        private static int _lastLoggedStartIndex;
        private static int _lastLoggedEndIndex;

        [STAThread]
        private static void Main()
        {
            try
            {
                // Se conserva un message loop STA oculto. THINC se inicializa y
                // se utiliza siempre desde este hilo, como en la prueba WinForms.
                _staDispatcher = new Control();
                IntPtr handle = _staDispatcher.Handle;

                Application.Idle += InitializeAndStart;
                Application.Run(new ApplicationContext());
            }
            catch (Exception ex)
            {
                Log("ERROR FATAL: " + ex);
            }
        }

        private static void InitializeAndStart(object sender, EventArgs e)
        {
            Application.Idle -= InitializeAndStart;

            try
            {
                if (Thread.CurrentThread.GetApartmentState() != ApartmentState.STA)
                    throw new InvalidOperationException("THINC requiere que el hilo principal sea STA.");

                // Mismo orden y tipo de inicializacion que la prueba funcional.
                _machine = new CMachine();
                _machine.Init();
                _variables = new CVariables();
                _variables.SetSubSystem(SubSystemEnum.NC_AL);
                _commonVariableCount = _variables.GetCommonVariableCount();

                if (_commonVariableCount < 1)
                    throw new InvalidOperationException(
                        "THINC reporto un numero no valido de variables comunes: " + _commonVariableCount + ".");

                _initialized = true;
                _initializationError = null;
                Log("THINC inicializado correctamente. Subsistema NC_AL. Variables disponibles: " +
                    _commonVariableCount + ". Lectura MTConnect dinamica desde " + MtConnectCurrentUrl +
                    ". ThincBridge V3.2 en puerto " + Port + ". Lectura y escritura habilitadas; cliente autorizado: " +
                    AllowedClientAddress + ". Las escrituras exigen confirm=true y expected_old_value.");
            }
            catch (Exception ex)
            {
                _initialized = false;
                _initializationError = ex.ToString();
                Log("ERROR al inicializar THINC: " + ex);
            }

            try
            {
                _listener = new TcpListener(IPAddress.Parse(BindAddress), Port);
                _listener.Start(20);
                _listenerRunning = true;
                Log("Servidor HTTP iniciado en http://" + BindAddress + ":" + Port +
                    "/. Cliente autorizado: " + AllowedClientAddress + ".");

                Thread listenerThread = new Thread(AcceptLoop);
                listenerThread.IsBackground = true;
                listenerThread.Name = "ThincBridgeHttpListener";
                listenerThread.Start();
            }
            catch (Exception ex)
            {
                _listenerRunning = false;
                _listenerError = ex.ToString();
                Log("ERROR al iniciar el servidor HTTP: " + ex);
            }
        }

        private static void AcceptLoop()
        {
            while (_listenerRunning)
            {
                try
                {
                    TcpClient client = _listener.AcceptTcpClient();
                    ThreadPool.QueueUserWorkItem(HandleClient, client);
                }
                catch (SocketException ex)
                {
                    _listenerError = ex.ToString();
                    Log("ERROR en listener TCP: " + ex.Message);
                    break;
                }
                catch (ObjectDisposedException)
                {
                    break;
                }
                catch (Exception ex)
                {
                    _listenerError = ex.ToString();
                    Log("ERROR inesperado en listener: " + ex);
                    break;
                }
            }
            _listenerRunning = false;
        }

        private static void HandleClient(object state)
        {
            using (TcpClient client = (TcpClient)state)
            {
                try
                {
                    client.ReceiveTimeout = 10000;
                    client.SendTimeout = 10000;

                    IPEndPoint remote = client.Client.RemoteEndPoint as IPEndPoint;
                    if (remote == null || remote.Address.ToString() != AllowedClientAddress)
                    {
                        WriteResponse(client, 403, "Forbidden", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Cliente no autorizado\"}");
                        return;
                    }

                    NetworkStream stream = client.GetStream();
                    StreamReader reader = new StreamReader(stream, Encoding.ASCII);
                    string requestLine = reader.ReadLine();
                    if (String.IsNullOrEmpty(requestLine) || requestLine.Length > 2048)
                    {
                        WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Solicitud HTTP no valida\"}");
                        return;
                    }

                    Dictionary<string, string> requestHeaders = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
                    int headerChars = requestLine.Length;
                    string header;
                    while (!String.IsNullOrEmpty(header = reader.ReadLine()))
                    {
                        headerChars += header.Length;
                        if (headerChars > 16384)
                        {
                            WriteResponse(client, 431, "Request Header Fields Too Large",
                                "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":\"Encabezados demasiado grandes\"}");
                            return;
                        }

                        int separator = header.IndexOf(':');
                        if (separator <= 0)
                        {
                            WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":\"Encabezado HTTP no valido\"}");
                            return;
                        }
                        string key = header.Substring(0, separator).Trim();
                        string value = header.Substring(separator + 1).Trim();
                        requestHeaders[key] = value;
                    }

                    string[] requestParts = requestLine.Split(' ');
                    if (requestParts.Length != 3 || String.IsNullOrWhiteSpace(requestParts[1]))
                    {
                        WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Linea HTTP no valida\"}");
                        return;
                    }

                    string method = requestParts[0].ToUpperInvariant();
                    if (method != "GET" && method != "POST")
                    {
                        WriteResponse(client, 405, "Method Not Allowed", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Metodo HTTP no permitido\"}");
                        return;
                    }

                    Uri requestUri;
                    try
                    {
                        requestUri = new Uri("http://localhost" + requestParts[1]);
                    }
                    catch
                    {
                        WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Ruta HTTP no valida\"}");
                        return;
                    }

                    string path = requestUri.AbsolutePath.TrimEnd('/').ToLowerInvariant();
                    if (method == "GET" && path == "/health")
                    {
                        WriteResponse(client, 200, "OK", "application/json; charset=utf-8", BuildHealthJson());
                        return;
                    }

                    if (!_initialized)
                    {
                        WriteResponse(client, 503, "Service Unavailable", "application/json; charset=utf-8",
                            "{\"ok\":false,\"initialized\":false,\"error\":" + JsonQuote(_initializationError) + "}");
                        return;
                    }

                    if (method == "GET" && path == "/api/common-variables")
                    {
                        try
                        {
                            // El listado sigue reflejando el intervalo que MTConnect publica.
                            CommonVariableRange range = GetPublishedCommonVariableRange();
                            double[] values = ReadCommonVariablesOnStaThread(range);
                            WriteResponse(client, 200, "OK", "application/json; charset=utf-8",
                                BuildVariablesJson(values, range));
                        }
                        catch (Exception ex)
                        {
                            Log("ERROR al leer rango publicado de variables comunes: " + ex);
                            WriteResponse(client, 500, "Internal Server Error", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":" + JsonQuote(ex.Message) + "}");
                        }
                        return;
                    }

                    if (method == "GET" && path == "/api/common-variable")
                    {
                        try
                        {
                            int index = ParseVariableIndex(requestUri.Query);
                            ValidateVariableIndex(index);
                            double value = ReadCommonVariableOnStaThread(index);
                            WriteResponse(client, 200, "OK", "application/json; charset=utf-8",
                                BuildSingleVariableJson(index, value));
                        }
                        catch (ArgumentException ex)
                        {
                            WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":" + JsonQuote(ex.Message) + "}");
                        }
                        catch (Exception ex)
                        {
                            Log("ERROR al leer variable comun individual: " + ex);
                            WriteResponse(client, 500, "Internal Server Error", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":" + JsonQuote(ex.Message) + "}");
                        }
                        return;
                    }

                    if (method == "POST" && path == "/api/common-variables/write")
                    {
                        if (!IsWriteEnabled())
                        {
                            WriteResponse(client, 423, "Locked", "application/json; charset=utf-8",
                                "{\"ok\":false,\"write_enabled\":false,\"error\":\"La escritura aun no esta disponible porque THINC o el listener no han terminado de inicializar.\"}");
                            return;
                        }

                        string contentType;
                        if (!requestHeaders.TryGetValue("Content-Type", out contentType) ||
                            !contentType.StartsWith("application/json", StringComparison.OrdinalIgnoreCase))
                        {
                            WriteResponse(client, 415, "Unsupported Media Type", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":\"Se requiere Content-Type application/json\"}");
                            return;
                        }

                        if (requestHeaders.ContainsKey("Transfer-Encoding"))
                        {
                            WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":\"Transfer-Encoding no esta soportado\"}");
                            return;
                        }

                        string lengthHeader;
                        int contentLength;
                        if (!requestHeaders.TryGetValue("Content-Length", out lengthHeader) ||
                            !Int32.TryParse(lengthHeader, NumberStyles.None, CultureInfo.InvariantCulture, out contentLength) ||
                            contentLength < 1 || contentLength > MaximumWriteBodyBytes)
                        {
                            WriteResponse(client, 413, "Payload Too Large", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":\"Content-Length no valido o superior al limite\"}");
                            return;
                        }

                        try
                        {
                            string body = ReadAsciiRequestBody(reader, contentLength);
                            CommonVariableWriteRequest writeRequest = DeserializeWriteRequest(body);
                            if (writeRequest == null)
                                throw new ArgumentException("El cuerpo JSON esta vacio.");
                            if (!writeRequest.Confirm)
                                throw new ArgumentException("La solicitud debe incluir confirm=true.");
                            if (Double.IsNaN(writeRequest.Value) || Double.IsInfinity(writeRequest.Value))
                                throw new ArgumentException("El nuevo valor debe ser numerico y finito.");
                            if (Double.IsNaN(writeRequest.ExpectedOldValue) || Double.IsInfinity(writeRequest.ExpectedOldValue))
                                throw new ArgumentException("expected_old_value debe ser numerico y finito.");

                            ValidateVariableIndex(writeRequest.Index);
                            CommonVariableWriteResult writeResult = WriteCommonVariableOnStaThread(
                                writeRequest.Index, writeRequest.Value, writeRequest.ExpectedOldValue);

                            if (!writeResult.PreconditionMatched)
                            {
                                Log("ESCRITURA RECHAZADA por cambio previo. CV" + writeResult.Index +
                                    ". Esperado=" + FormatNumber(writeRequest.ExpectedOldValue) +
                                    ", actual=" + FormatNumber(writeResult.OldValue) + ". No se escribio.");
                                WriteResponse(client, 409, "Conflict", "application/json; charset=utf-8",
                                    BuildWriteConflictJson(writeResult, writeRequest.ExpectedOldValue));
                                return;
                            }

                            if (!writeResult.WriteApplied || !writeResult.Verified)
                            {
                                Log("ADVERTENCIA: escritura de CV" + writeResult.Index +
                                    " aplicada pero no verificada. Solicitado=" + FormatNumber(writeResult.RequestedValue) +
                                    ", lectura posterior=" + FormatNumber(writeResult.VerifiedValue) + ".");
                                WriteResponse(client, 500, "Internal Server Error", "application/json; charset=utf-8",
                                    BuildWriteUnverifiedJson(writeResult));
                                return;
                            }

                            Log("ESCRITURA VERIFICADA CV" + writeResult.Index +
                                ". Anterior=" + FormatNumber(writeResult.OldValue) +
                                ", nuevo=" + FormatNumber(writeResult.RequestedValue) + ".");
                            WriteResponse(client, 200, "OK", "application/json; charset=utf-8",
                                BuildWriteSuccessJson(writeResult));
                        }
                        catch (ArgumentException ex)
                        {
                            WriteResponse(client, 400, "Bad Request", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":" + JsonQuote(ex.Message) + "}");
                        }
                        catch (Exception ex)
                        {
                            Log("ERROR al escribir variable comun: " + ex);
                            WriteResponse(client, 500, "Internal Server Error", "application/json; charset=utf-8",
                                "{\"ok\":false,\"error\":" + JsonQuote(ex.Message) + "}");
                        }
                        return;
                    }

                    if (path == "/api/common-variable" && method != "GET")
                    {
                        WriteResponse(client, 405, "Method Not Allowed", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Use GET para consultar una variable\"}");
                    }
                    else if (path == "/api/common-variables/write" && method != "POST")
                    {
                        WriteResponse(client, 405, "Method Not Allowed", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Use POST para solicitar una escritura\"}");
                    }
                    else
                    {
                        WriteResponse(client, 404, "Not Found", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Ruta no encontrada\"}");
                    }
                }
                catch (Exception ex)
                {
                    Log("ERROR atendiendo solicitud HTTP: " + ex);
                    try
                    {
                        WriteResponse(client, 500, "Internal Server Error", "application/json; charset=utf-8",
                            "{\"ok\":false,\"error\":\"Error interno del puente\"}");
                    }
                    catch { }
                }
            }
        }

        private static bool IsWriteEnabled()
        {
            // Esta version permite escribir cuando THINC y el servidor HTTP estan listos.
            return _initialized && _listenerRunning;
        }

        private static string ReadAsciiRequestBody(StreamReader reader, int contentLength)
        {
            char[] buffer = new char[contentLength];
            int offset = 0;
            while (offset < contentLength)
            {
                int read = reader.Read(buffer, offset, contentLength - offset);
                if (read <= 0)
                    throw new EndOfStreamException("La solicitud HTTP termino antes de completar el cuerpo JSON.");
                offset += read;
            }

            for (int i = 0; i < buffer.Length; i++)
            {
                if (buffer[i] > 127)
                    throw new ArgumentException("El JSON de escritura debe contener caracteres ASCII.");
            }
            return new String(buffer);
        }

        private static CommonVariableWriteRequest DeserializeWriteRequest(string body)
        {
            byte[] bytes = Encoding.UTF8.GetBytes(body);
            DataContractJsonSerializer serializer = new DataContractJsonSerializer(typeof(CommonVariableWriteRequest));
            using (MemoryStream memory = new MemoryStream(bytes))
            {
                return serializer.ReadObject(memory) as CommonVariableWriteRequest;
            }
        }

        private static int ParseVariableIndex(string query)
        {
            if (String.IsNullOrWhiteSpace(query))
                throw new ArgumentException("Falta el parametro index. Ejemplo: ?index=5.");

            string[] parts = query.TrimStart('?').Split('&');
            int found = 0;
            int index = 0;
            foreach (string part in parts)
            {
                string[] pair = part.Split(new char[] { '=' }, 2);
                if (pair.Length == 2 && String.Equals(pair[0], "index", StringComparison.OrdinalIgnoreCase))
                {
                    if (!Int32.TryParse(Uri.UnescapeDataString(pair[1]), NumberStyles.Integer,
                        CultureInfo.InvariantCulture, out index))
                        throw new ArgumentException("El parametro index debe ser un entero.");
                    found++;
                }
            }

            if (found != 1)
                throw new ArgumentException("Debe indicarse exactamente un parametro index.");
            return index;
        }

        private static void ValidateVariableIndex(int index)
        {
            if (index < 1 || index > _commonVariableCount)
                throw new ArgumentOutOfRangeException("index", "El indice debe estar entre CV1 y CV" +
                    _commonVariableCount.ToString(CultureInfo.InvariantCulture) + ".");
        }

        private sealed class CommonVariableRange
        {
            public int StartIndex;
            public int EndIndex;

            public int Count
            {
                get { return EndIndex - StartIndex + 1; }
            }
        }

        private static CommonVariableRange GetPublishedCommonVariableRange()
        {
            HttpWebRequest request = (HttpWebRequest)WebRequest.Create(MtConnectCurrentUrl);
            request.Method = "GET";
            request.Accept = "application/xml, text/xml";
            request.Timeout = MtConnectTimeoutMs;
            request.ReadWriteTimeout = MtConnectTimeoutMs;
            request.Proxy = null;

            string xmlText;
            using (HttpWebResponse response = (HttpWebResponse)request.GetResponse())
            {
                if (response.StatusCode != HttpStatusCode.OK)
                    throw new ApplicationException("MTConnect respondio HTTP " +
                        ((int)response.StatusCode).ToString(CultureInfo.InvariantCulture) + ".");

                using (Stream responseStream = response.GetResponseStream())
                using (MemoryStream memory = new MemoryStream())
                {
                    byte[] buffer = new byte[8192];
                    int bytesRead;
                    while ((bytesRead = responseStream.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        if (memory.Length + bytesRead > MaximumMtConnectResponseBytes)
                            throw new InvalidDataException("La respuesta de MTConnect excede el limite permitido.");
                        memory.Write(buffer, 0, bytesRead);
                    }
                    xmlText = Encoding.UTF8.GetString(memory.ToArray());
                }
            }

            if (String.IsNullOrEmpty(xmlText))
                throw new InvalidDataException("MTConnect devolvio una respuesta vacia.");

            XmlDocument document = new XmlDocument();
            document.XmlResolver = null;
            XmlReaderSettings settings = new XmlReaderSettings();
            settings.DtdProcessing = DtdProcessing.Prohibit;
            settings.XmlResolver = null;

            using (StringReader stringReader = new StringReader(xmlText.TrimStart('\uFEFF')))
            using (XmlReader xmlReader = XmlReader.Create(stringReader, settings))
            {
                document.Load(xmlReader);
            }

            XmlNode selectedNode = null;
            List<XmlNode> commonVariableNodes = new List<XmlNode>();
            XmlNodeList allNodes = document.GetElementsByTagName("*");

            foreach (XmlNode node in allNodes)
            {
                if (!String.Equals(node.LocalName, "Variables", StringComparison.OrdinalIgnoreCase))
                    continue;

                string dataItemId = GetAttributeValue(node, "dataItemId");
                string name = GetAttributeValue(node, "name");
                bool isCommonVariable =
                    dataItemId.IndexOf("CommonVariable", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    name.IndexOf("CommonVariable", StringComparison.OrdinalIgnoreCase) >= 0;

                if (!isCommonVariable)
                    continue;

                commonVariableNodes.Add(node);

                if (String.Equals(dataItemId, PreferredCommonVariableDataItemId, StringComparison.OrdinalIgnoreCase) ||
                    String.Equals(name, PreferredCommonVariableName, StringComparison.OrdinalIgnoreCase))
                {
                    selectedNode = node;
                    break;
                }
            }

            if (selectedNode == null && commonVariableNodes.Count == 1)
                selectedNode = commonVariableNodes[0];

            if (selectedNode == null && commonVariableNodes.Count > 1)
                throw new InvalidDataException(
                    "MTConnect publico varios grupos de variables comunes y no se pudo identificar de forma unica p1CommonVariable.");

            if (selectedNode == null)
                throw new InvalidDataException(
                    "No se encontro en MTConnect un elemento Variables correspondiente a variables comunes.");

            string publishedValues = selectedNode.InnerText;
            if (String.IsNullOrWhiteSpace(publishedValues))
                throw new InvalidDataException("MTConnect encontro las variables comunes, pero no publico indices.");

            bool[] foundIndexes = new bool[_commonVariableCount + 1];
            int minimumIndex = Int32.MaxValue;
            int maximumIndex = 0;
            int foundCount = 0;

            string[] tokens = publishedValues.Split((char[])null, StringSplitOptions.RemoveEmptyEntries);
            foreach (string token in tokens)
            {
                int colonPosition = token.IndexOf(':');
                if (colonPosition <= 0)
                    continue;

                string indexText = token.Substring(0, colonPosition);
                int index;
                if (!Int32.TryParse(indexText, NumberStyles.Integer,
                    CultureInfo.InvariantCulture, out index))
                    continue;

                if (index < 1 || index > _commonVariableCount)
                    throw new InvalidDataException("MTConnect publico el indice " + index +
                        ", pero THINC reporta un rango valido de 1 a " + _commonVariableCount + ".");

                if (!foundIndexes[index])
                {
                    foundIndexes[index] = true;
                    foundCount++;
                }

                if (index < minimumIndex) minimumIndex = index;
                if (index > maximumIndex) maximumIndex = index;
            }

            if (foundCount == 0 || maximumIndex < minimumIndex)
                throw new InvalidDataException(
                    "No se pudieron extraer indices numericos de las variables comunes publicadas por MTConnect.");

            // El puente lee el intervalo minimo-maximo. Si MTConnect publica
            // huecos, detenemos la lectura para no asumir un rango incorrecto.
            for (int index = minimumIndex; index <= maximumIndex; index++)
            {
                if (!foundIndexes[index])
                    throw new InvalidDataException("El rango publicado por MTConnect no es continuo; falta el indice " + index + ".");
            }

            CommonVariableRange range = new CommonVariableRange();
            range.StartIndex = minimumIndex;
            range.EndIndex = maximumIndex;

            lock (RangeLogLock)
            {
                if (_lastLoggedStartIndex != range.StartIndex || _lastLoggedEndIndex != range.EndIndex)
                {
                    Log("Rango MTConnect detectado/actualizado: CV" + range.StartIndex +
                        " a CV" + range.EndIndex + " (" + range.Count + " variables).");
                    _lastLoggedStartIndex = range.StartIndex;
                    _lastLoggedEndIndex = range.EndIndex;
                }
            }

            return range;
        }

        private static string GetAttributeValue(XmlNode node, string attributeName)
        {
            if (node == null || node.Attributes == null)
                return String.Empty;

            XmlAttribute attribute = node.Attributes[attributeName];
            return attribute == null ? String.Empty : attribute.Value;
        }

        private static double ReadCommonVariableOnStaThread(int index)
        {
            if (!_initialized || _variables == null)
                throw new InvalidOperationException("THINC no esta inicializado.");
            ValidateVariableIndex(index);

            double value = 0.0;
            Exception operationError = null;
            ManualResetEvent completed = new ManualResetEvent(false);

            _staDispatcher.BeginInvoke((MethodInvoker)delegate
            {
                try
                {
                    _variables.SetSubSystem(SubSystemEnum.NC_AL);
                    value = _variables.GetCommonVariableValue(index);
                }
                catch (Exception ex)
                {
                    operationError = ex;
                }
                finally
                {
                    completed.Set();
                }
            });

            bool finished = completed.WaitOne(StaReadTimeoutMs);
            if (!finished)
                throw new TimeoutException("THINC no respondio al consultar CV" + index +
                    ". No se puede asumir el resultado; vuelve a consultar antes de continuar.");
            completed.Close();
            if (operationError != null)
                throw new ApplicationException("THINC no pudo leer CV" + index + ".", operationError);
            return value;
        }

        private sealed class DispatchState
        {
            public readonly object Sync = new object();
            public bool Started;
            public bool Cancelled;
        }

        private static CommonVariableWriteResult WriteCommonVariableOnStaThread(
            int index, double value, double expectedOldValue)
        {
            if (!_initialized || _variables == null)
                throw new InvalidOperationException("THINC no esta inicializado.");
            ValidateVariableIndex(index);
            if (Double.IsNaN(value) || Double.IsInfinity(value) ||
                Double.IsNaN(expectedOldValue) || Double.IsInfinity(expectedOldValue))
                throw new ArgumentException("Los valores deben ser numericos y finitos.");

            CommonVariableWriteResult result = new CommonVariableWriteResult();
            result.Index = index;
            result.RequestedValue = value;
            Exception operationError = null;
            ManualResetEvent completed = new ManualResetEvent(false);
            DispatchState dispatch = new DispatchState();

            _staDispatcher.BeginInvoke((MethodInvoker)delegate
            {
                lock (dispatch.Sync)
                {
                    if (dispatch.Cancelled)
                    {
                        completed.Set();
                        return;
                    }
                    dispatch.Started = true;
                }

                try
                {
                    // Leer, comparar, escribir y verificar sin salir del hilo STA.
                    _variables.SetSubSystem(SubSystemEnum.NC_AL);
                    result.OldValue = _variables.GetCommonVariableValue(index);
                    result.VerifiedValue = result.OldValue;

                    if (!NumbersAlmostEqual(result.OldValue, expectedOldValue))
                    {
                        result.PreconditionMatched = false;
                        return;
                    }

                    result.PreconditionMatched = true;
                    _variables.SetCommonVariableValue(index, value);
                    result.WriteApplied = true;
                    result.VerifiedValue = _variables.GetCommonVariableValue(index);
                    result.Verified = NumbersAlmostEqual(result.VerifiedValue, value);
                }
                catch (Exception ex)
                {
                    operationError = ex;
                }
                finally
                {
                    completed.Set();
                }
            });

            bool finished = completed.WaitOne(StaReadTimeoutMs);
            if (!finished)
            {
                bool cancelledBeforeStart = false;
                lock (dispatch.Sync)
                {
                    if (!dispatch.Started)
                    {
                        dispatch.Cancelled = true;
                        cancelledBeforeStart = true;
                    }
                }
                // No cerrar el evento aqui: el delegado STA aun podria señalarlo
                // al terminar. En caso de timeout, el llamador debe consultar el
                // valor actual antes de repetir cualquier solicitud.
                if (cancelledBeforeStart)
                    throw new TimeoutException("La escritura no se ejecuto porque el hilo THINC no inicio la operacion. No se modifico la variable.");
                throw new TimeoutException("THINC excedio el tiempo despues de iniciar la operacion de escritura. El resultado es indeterminado: NO repitas la escritura; consulta la variable antes de intentar otra operacion.");
            }

            completed.Close();
            if (operationError != null)
                throw new ApplicationException("THINC reporto un error durante la escritura o lectura de verificacion.", operationError);
            return result;
        }

        private static bool NumbersAlmostEqual(double left, double right)
        {
            if (Double.IsNaN(left) || Double.IsInfinity(left) ||
                Double.IsNaN(right) || Double.IsInfinity(right))
                return false;
            double tolerance = Math.Max(0.000000001, Math.Max(Math.Abs(left), Math.Abs(right)) * 0.000000001);
            return Math.Abs(left - right) <= tolerance;
        }

        private static string FormatNumber(double value)
        {
            return value.ToString("R", CultureInfo.InvariantCulture);
        }

        private static double[] ReadCommonVariablesOnStaThread(CommonVariableRange range)
        {
            if (!_initialized || _variables == null)
                throw new InvalidOperationException("THINC no esta inicializado.");
            if (range == null || range.StartIndex < 1 || range.EndIndex < range.StartIndex ||
                range.EndIndex > _commonVariableCount)
                throw new ArgumentOutOfRangeException("range", "El rango de variables solicitado no es valido.");

            double[] values = null;
            Exception readError = null;
            ManualResetEvent completed = new ManualResetEvent(false);

            _staDispatcher.BeginInvoke((MethodInvoker)delegate
            {
                try
                {
                    // Todas las llamadas a THINC se ejecutan en el mismo hilo STA.
                    _variables.SetSubSystem(SubSystemEnum.NC_AL);
                    values = new double[range.Count];
                    for (int offset = 0; offset < range.Count; offset++)
                    {
                        int index = range.StartIndex + offset;
                        values[offset] = _variables.GetCommonVariableValue(index);
                    }
                }
                catch (Exception ex)
                {
                    readError = ex;
                }
                finally
                {
                    completed.Set();
                }
            });

            if (!completed.WaitOne(StaReadTimeoutMs))
                throw new TimeoutException("THINC no respondio dentro de " +
                    (StaReadTimeoutMs / 1000).ToString(CultureInfo.InvariantCulture) +
                    " segundos. Vuelve a consultar antes de continuar.");

            completed.Close();

            if (readError != null)
                throw new ApplicationException("THINC no pudo leer las variables comunes.", readError);

            return values;
        }

        private static string BuildHealthJson()
        {
            bool writeEnabled = _initialized && _listenerRunning && IsWriteEnabled();
            return "{\"ok\":true,\"service\":\"ThincBridge\",\"initialized\":" +
                (_initialized ? "true" : "false") +
                ",\"listener_running\":" + (_listenerRunning ? "true" : "false") +
                ",\"subsystem\":\"NC_AL\",\"port\":" + Port.ToString(CultureInfo.InvariantCulture) +
                ",\"read_only\":" + (writeEnabled ? "false" : "true") +
                ",\"write_enabled\":" + (writeEnabled ? "true" : "false") +
                ",\"write_requires_confirm\":true,\"write_requires_expected_old_value\":true,\"common_variable_min_index\":1,\"common_variable_count\":" +
                _commonVariableCount.ToString(CultureInfo.InvariantCulture) +
                ",\"range_source\":\"MTConnect current\",\"mtconnect_url\":" + JsonQuote(MtConnectCurrentUrl) +
                ",\"initialization_error\":" + JsonQuote(_initializationError) +
                ",\"listener_error\":" + JsonQuote(_listenerError) + "}";
        }

        private static string BuildVariablesJson(double[] values, CommonVariableRange range)
        {
            StringBuilder json = new StringBuilder();
            json.Append("{\"ok\":true,\"service\":\"ThincBridge\",\"subsystem\":\"NC_AL\",");
            json.Append("\"count\":").Append(values.Length.ToString(CultureInfo.InvariantCulture)).Append(',');
            json.Append("\"start_index\":").Append(range.StartIndex.ToString(CultureInfo.InvariantCulture)).Append(',');
            json.Append("\"end_index\":").Append(range.EndIndex.ToString(CultureInfo.InvariantCulture)).Append(',');
            json.Append("\"range_source\":\"MTConnect current\",");
            json.Append("\"read_only\":").Append(IsWriteEnabled() ? "false" : "true").Append(',');
            json.Append("\"timestamp\":").Append(JsonQuote(DateTime.Now.ToString("o", CultureInfo.InvariantCulture))).Append(',');
            json.Append("\"variables\":[");

            for (int i = 0; i < values.Length; i++)
            {
                if (i > 0) json.Append(',');
                int variableIndex = range.StartIndex + i;
                json.Append("{\"index\":").Append(variableIndex.ToString(CultureInfo.InvariantCulture));
                json.Append(",\"value\":");
                if (Double.IsNaN(values[i]) || Double.IsInfinity(values[i]))
                    json.Append("null");
                else
                    json.Append(values[i].ToString("R", CultureInfo.InvariantCulture));
                json.Append('}');
            }

            json.Append("]}");
            return json.ToString();
        }

        private static string BuildSingleVariableJson(int index, double value)
        {
            return "{\"ok\":true,\"service\":\"ThincBridge\",\"subsystem\":\"NC_AL\",\"index\":" +
                index.ToString(CultureInfo.InvariantCulture) + ",\"value\":" + FormatNumber(value) +
                ",\"source\":\"THINC API individual\",\"read_only\":" + (IsWriteEnabled() ? "false" : "true") + ",\"timestamp\":" +
                JsonQuote(DateTime.Now.ToString("o", CultureInfo.InvariantCulture)) + "}";
        }

        private static string BuildWriteSuccessJson(CommonVariableWriteResult result)
        {
            return "{\"ok\":true,\"service\":\"ThincBridge\",\"subsystem\":\"NC_AL\",\"index\":" +
                result.Index.ToString(CultureInfo.InvariantCulture) +
                ",\"old_value\":" + FormatNumber(result.OldValue) +
                ",\"requested_value\":" + FormatNumber(result.RequestedValue) +
                ",\"verified_value\":" + FormatNumber(result.VerifiedValue) +
                ",\"write_applied\":true,\"verified\":true,\"read_only\":false,\"timestamp\":" +
                JsonQuote(DateTime.Now.ToString("o", CultureInfo.InvariantCulture)) + "}";
        }

        private static string BuildWriteConflictJson(CommonVariableWriteResult result, double expectedOldValue)
        {
            return "{\"ok\":false,\"conflict\":true,\"write_applied\":false,\"index\":" +
                result.Index.ToString(CultureInfo.InvariantCulture) +
                ",\"expected_old_value\":" + FormatNumber(expectedOldValue) +
                ",\"current_value\":" + FormatNumber(result.OldValue) +
                ",\"error\":\"El valor actual cambio desde la consulta; no se realizo la escritura. Vuelve a consultar la variable.\"}";
        }

        private static string BuildWriteUnverifiedJson(CommonVariableWriteResult result)
        {
            return "{\"ok\":false,\"write_applied\":" + (result.WriteApplied ? "true" : "false") +
                ",\"verified\":false,\"index\":" + result.Index.ToString(CultureInfo.InvariantCulture) +
                ",\"old_value\":" + FormatNumber(result.OldValue) +
                ",\"requested_value\":" + FormatNumber(result.RequestedValue) +
                ",\"verified_value\":" + FormatNumber(result.VerifiedValue) +
                ",\"error\":\"No se pudo confirmar que el valor solicitado quedara almacenado. Consulta el estado actual antes de repetir.\"}";
        }

        private static string JsonQuote(string value)
        {
            if (value == null) return "null";
            StringBuilder result = new StringBuilder();
            result.Append('"');
            for (int i = 0; i < value.Length; i++)
            {
                char c = value[i];
                switch (c)
                {
                    case '"': result.Append("\\\""); break;
                    case '\\': result.Append("\\\\"); break;
                    case '\r': result.Append("\\r"); break;
                    case '\n': result.Append("\\n"); break;
                    case '\t': result.Append("\\t"); break;
                    default:
                        if (c < 32) result.Append("\\u").Append(((int)c).ToString("x4"));
                        else result.Append(c);
                        break;
                }
            }
            result.Append('"');
            return result.ToString();
        }

        private static void WriteResponse(TcpClient client, int statusCode, string statusText,
            string contentType, string body)
        {
            byte[] bodyBytes = Encoding.UTF8.GetBytes(body ?? "");
            string headers = "HTTP/1.1 " + statusCode.ToString(CultureInfo.InvariantCulture) + " " + statusText + "\r\n" +
                "Content-Type: " + contentType + "\r\n" +
                "Content-Length: " + bodyBytes.Length.ToString(CultureInfo.InvariantCulture) + "\r\n" +
                "Cache-Control: no-store\r\n" +
                "X-Content-Type-Options: nosniff\r\n" +
                "Connection: close\r\n\r\n";
            byte[] headerBytes = Encoding.ASCII.GetBytes(headers);
            NetworkStream stream = client.GetStream();
            stream.Write(headerBytes, 0, headerBytes.Length);
            stream.Write(bodyBytes, 0, bodyBytes.Length);
            stream.Flush();
        }

        private static void Log(string message)
        {
            try
            {
                string logPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "ThincBridge.log");
                lock (LogLock)
                {
                    File.AppendAllText(logPath,
                        DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff", CultureInfo.InvariantCulture) +
                        "  " + message + Environment.NewLine, Encoding.UTF8);
                }
            }
            catch
            {
                // El registro no debe cerrar el puente si el disco no esta disponible.
            }
        }
    }
}
