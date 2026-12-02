# Okuma Central

**Aplicación para la consulta y modificación controlada de variables comunes en tornos CNC Okuma.**

## Descripción del proyecto

Okuma Central es un proyecto de desarrollo de software orientado a facilitar la consulta y modificación de variables comunes de controles CNC Okuma mediante una aplicación de escritorio.

La solución integra una interfaz gráfica desarrollada en Python y un puente de comunicación desarrollado en C#, utilizando la API THINC de Okuma para interactuar con el control CNC.

Adicionalmente, se contempla el uso de MTConnect para obtener información de monitoreo de la máquina.

## Objetivo

Desarrollar una herramienta que permita consultar y modificar variables comunes de controles CNC Okuma desde una interfaz gráfica, mediante una arquitectura de comunicación que integre Python, C# y la API THINC.

## Arquitectura del sistema

El proyecto está integrado por los siguientes componentes:

| Componente | Descripción |
|---|---|
| Okuma Central Monitor | Aplicación gráfica desarrollada en Python. |
| ThincBridge V3.2 | Puente de comunicación desarrollado en C#. |
| Okuma THINC API | API utilizada para interactuar con el control CNC. |
| MTConnect | Tecnología complementaria para obtener información de monitoreo. |
| HTTP | Protocolo utilizado para intercambiar solicitudes y respuestas entre la aplicación y el puente. |

### Flujo de comunicación

**Consulta y modificación de variables comunes:**

Python → HTTP → ThincBridge V3.2 → THINC API → Control CNC Okuma.

**Monitoreo:**

MTConnect permite obtener información operativa de la máquina. Esta ruta es independiente del mecanismo utilizado para escribir variables comunes.

## Funcionalidades principales

- Consulta de variables comunes del control CNC.
- Modificación controlada de variables comunes.
- Validación del valor actual antes de realizar una modificación.
- Confirmación explícita de las operaciones de escritura.
- Validación del valor anterior esperado (`expected_old_value`).
- Lectura posterior a la escritura para verificar el resultado.
- Recepción de respuestas y resultados de operación mediante HTTP.
- Obtención complementaria de información mediante MTConnect.

## Tecnologías utilizadas

| Tecnología | Aplicación |
|---|---|
| Python | Desarrollo de la interfaz gráfica. |
| C# | Desarrollo de ThincBridge V3.2. |
| Okuma THINC API | Comunicación con el control CNC. |
| MTConnect | Monitoreo industrial. |
| HTTP | Intercambio de información entre componentes. |
| TCP/IP | Comunicación de red. |
| Windows | Entorno de ejecución. |

## Pruebas y validación

Se realizó una prueba funcional controlada en un torno Okuma de referencia.

Durante esta prueba se verificaron las siguientes operaciones:

1. Lectura de una variable común.
2. Modificación controlada de la variable CV1.
3. Lectura posterior a la modificación.
4. Verificación de que el valor obtenido coincidiera con el valor solicitado.

La prueba permitió comprobar la comunicación entre la aplicación, el puente ThincBridge V3.2 y el control CNC.

**Alcance:** los resultados corresponden a una prueba funcional realizada en una máquina de referencia. No representan una implementación productiva ni la validación de integración en todos los tornos de la planta.

## Estructura del proyecto

La organización prevista para el repositorio es:

```text
Okuma-central/
│
├── docs/
│   └── Documentación y recursos del proyecto
│
├── mtconnect/
│   └── Componentes relacionados con MTConnect
│
├── tests/
│   └── Pruebas del proyecto
│
├── thinc/
│   └── Componentes de comunicación THINC
│
├── ThincBridge_V3_2/
│   └── Puente de comunicación C#
│
├── ui/
│   └── Elementos de la interfaz gráfica
│
└── main.py
```

## Créditos y referencias

Para el desarrollo y comprensión de la comunicación con los controles Okuma se consultaron recursos técnicos y documentación oficial.

### Repositorio de referencia de Okuma

**Okuma America Corporation – Open API SDK**

https://github.com/OkumaAmerica/Open-API-SDK

Se consultó especialmente el siguiente ejemplo:

**API Common Variables – CS_MC – Form1.cs**

https://github.com/OkumaAmerica/Open-API-SDK/blob/master/Examples/API%20Common%20Variables/CS_MC/Form1.cs

Este ejemplo fue utilizado como referencia técnica para comprender la inicialización de THINC API y las operaciones de lectura y escritura de variables comunes mediante C#.

Se reconoce a Okuma America Corporation como titular y responsable del repositorio y de sus recursos originales. Su inclusión en esta sección tiene fines de atribución y referencia técnica; no implica afiliación, patrocinio ni aprobación oficial de Okuma hacia este proyecto.

### Documentación complementaria

- **MTConnect:** https://docs.mtconnect.org/
- **Python:** https://docs.python.org/3/
- **Microsoft C#:** https://learn.microsoft.com/dotnet/csharp/
- **HTTP – RFC 9110:** https://www.rfc-editor.org/rfc/rfc9110.html

## Consideraciones de seguridad

Este proyecto interactúa con variables de controles CNC. Por ello:

- Las operaciones de escritura deben realizarse en condiciones controladas y con autorización del personal responsable.
- No deben publicarse credenciales, direcciones IP internas ni configuraciones sensibles de la red industrial.
- No deben incorporarse bibliotecas, archivos DLL o componentes propietarios sin contar con autorización para su distribución.
- La ejecución del proyecto requiere un entorno compatible con Okuma THINC API.

## Estado del proyecto

**Prototipo funcional con prueba de escritura y verificación realizada en un torno Okuma de referencia.**

El proyecto constituye una base para continuar el desarrollo y evaluar una futura implementación centralizada.
