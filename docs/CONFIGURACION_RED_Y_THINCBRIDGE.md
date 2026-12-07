# Configuración de red y ThincBridge V3.2

## Objetivo

Okuma Central descubre agentes MTConnect disponibles en las redes privadas asociadas a adaptadores físicos activos de la computadora central. En Windows se prioriza Ethernet físico y después Wi-Fi físico; los adaptadores virtuales de VMware, VirtualBox e Hyper-V se excluyen del descubrimiento automático.

## Puertos

- TCP 5000: Agent MTConnect principal.
- TCP 5001: puerto alternativo contemplado durante el descubrimiento.
- TCP 5010: API HTTP del ThincBridge V3.2 existente en cada CNC.

La detección en 5000/5001 solo encuentra dispositivos MTConnect. No demuestra que la comunicación con ThincBridge esté disponible; por eso Okuma Central comprueba `/health` en 5010 por separado.

## Requisitos de red

1. La computadora central debe tener conectividad IP con la subred donde se encuentran los CNC.
2. El firewall y las ACL de red deben permitir consultar los puertos TCP 5000/5001 y 5010 según corresponda.
3. Cada ThincBridge existente debe estar escuchando en su interfaz y puerto configurados.
4. La lista de clientes autorizados del puente debe permitir la conexión de la computadora central.
5. Si la IP de la computadora central cambia y el puente utiliza una lista fija de IP autorizadas, será necesario actualizar esa autorización mediante el procedimiento aprobado de la planta.

## Descubrimiento automático

La aplicación obtiene las interfaces físicas activas y sus redes IPv4 privadas. En Windows, la interfaz Ethernet física se explora primero; después se exploran las demás interfaces físicas activas, como Wi-Fi. Los adaptadores virtuales de VMware, VirtualBox e Hyper-V no se incluyen en el escaneo automático.

No se establece un máximo fijo de tornos. Solo se detectan equipos en redes a las que la computadora central tiene conectividad y permiso de exploración. VLAN aisladas, firewalls o ACL pueden impedir la detección aunque MTConnect esté instalado.

## ThincBridge existente

Esta versión conserva el código fuente original de ThincBridge V3.2. No modifica ni reemplaza los ejecutables o servicios TSS existentes. Antes de consultar o modificar variables comunes, Okuma Central verifica por separado la respuesta del puente en el puerto TCP 5010.

El puente original puede aplicar restricciones de dirección IP del servidor y del cliente. La selección automática de un CNC por MTConnect no elimina esas restricciones. No se debe abrir el puerto 5010 a redes no confiables ni eliminar las reglas de acceso sin autorización de TI/OT.

Las escrituras continúan sujetas a las validaciones del puente: confirmación explícita, valor anterior esperado, validación del índice y lectura de verificación posterior.
