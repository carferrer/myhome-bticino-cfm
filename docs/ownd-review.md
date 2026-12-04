# Revisión de OWNd — 2026-12-04

Se revisaron los módulos completos `connection.py`, `discovery.py`, `message.py`
y el inicializador del paquete incluido en `custom_components/myhome/ownd`.
La referencia de origen y las licencias se conservan en `ownd/NOTICE.txt`.
Los cambios se mantienen aquí y no requieren instalar `carferrer/myhome-OWNd`.

## Errores corregidos

| Área | Fallo y corrección |
| --- | --- |
| Autenticación | Las secuencias inesperadas podían terminar en éxito. Ahora se exige el saludo, el desafío permitido y su confirmación. Se verifican ambos algoritmos SHA y la autenticación clásica; un desafío o resultado incorrecto nunca autentica. |
| Nonces y credenciales | El nonce del cliente usa `secrets`; se valida la representación decimal de los dígitos hexadecimales y se compara la respuesta con `compare_digest`. Se eliminan impresiones de la contraseña del modo de diagnóstico. |
| Conexiones | Las fábricas devuelven una sesión conectada o un error. Se cierran las conexiones fallidas, canceladas y de un solo uso, con tiempos máximos para negociación, ACK y cierre. Una trama demasiado larga provoca desconexión y no bloquea el lector. |
| Envío | Un bloqueo por sesión serializa los intercambios completos. Solo se reintenta un NACK explícito, hasta tres veces; un corte o ACK perdido no provoca repetir una orden que puede haberse ejecutado. |
| Descubrimiento | Se aceptan cabeceras SSDP sin depender de mayúsculas y motivos HTTP de varias palabras; se ignoran datagramas inválidos, repetidos o fuera de límite. El socket UDP se vincula explícitamente y siempre se cierra. |
| UPnP/SOAP | Las respuestas HTTP tienen plazo y límite de tamaño, comprobación de estado y cierre de recursos. Se toleran espacios de nombres y campos opcionales, se rechazan DTD y entidades XML y se conserva el puerto 20000 para gateways sin la acción SOAP. Un equipo con descripción inválida no invalida los demás. |
| Identificación | Las fábricas conservan la contraseña y no modifican el diccionario recibido. La ausencia de resultados produce un error comprensible. El flujo de HA descarta identificadores inválidos y permite entrada manual si falla multicast. |
| Analizador | Se inicializan las propiedades de señalización, se corrigen las llamadas a sus predicados y se rechazan cargas incompletas sin interrumpir el receptor. También se protege la entrada directa del servicio de mensajes. Se conservan WHAT y DIMENSION cuando valen cero. |
| Iluminación y CEN | Las notificaciones sin estado de encendido no cambian la luz. Se admiten respuestas de brillo sin transición. Las propiedades de CEN no intentan convertir el estado ausente de una pulsación. |
| Climatización | Se interpreta el signo de las temperaturas, se conserva la actividad si cualquiera de las válvulas está activa, se tolera la ausencia del parámetro opcional de actuador y se valida humedad/velocidad. |
| Energía | Se corrige el tipo del mes, la captura de parámetros de las consultas, la duplicación de `#0` y los cálculos de fechas bisiestas. Las consultas y respuestas diarias distinguen año natural actual y anterior según WHO 18, sin desplazar diciembre otro año hacia atrás. Se rechazan fechas imposibles sin crear eventos parciales. Se validan horas, meses, años y duración; se descartan consultas horarias futuras o fuera del intervalo admitido. |
| Reloj | La fecha y hora se calculan directamente en la zona solicitada, incluidos horario de verano y cruce de medianoche. Los desplazamientos de fracciones de hora se rechazan porque el formato utilizado solo representa horas enteras. |
| Comandos | Se validan brillo, posición, transición, duración y modo; se normalizan direcciones numéricas de climatización y cámaras. Se corrige la trama de recepción de vídeo WHO 7, incluido el asterisco final documentado. |

## Compatibilidad y deprecaciones

El mínimo declarado es Home Assistant 2026.11.0. GitHub Actions instala
Home Assistant 2026.11.0 y 2026.12.0 sobre Python 3.14 y ejecuta todas las pruebas
con sus APIs reales, además de `pip check`, Ruff, HACS y Hassfest. La importación
del protocolo se comprueba sin el paquete externo `OWNd` instalado.

Se revisaron los usos de `asyncio`, sockets, HTTP, XML, fechas y criptografía.
El código usa `get_running_loop`, `asyncio.timeout`, contextos asíncronos de
`aiohttp` y objetos de fecha con zona. No se encontraron llamadas deprecadas
pendientes en el paquete revisado. La matriz convierte los avisos
`DeprecationWarning` y `FutureWarning` originados en el código propio en errores.
Los algoritmos de autenticación clásica y SHA-1 se conservan para gateways que
los requieren; forman parte de su protocolo y no son una API de Python retirada.

La integración ya migra el registro de servicios de entidad, las propiedades
nativas de temperatura, el registro de dispositivos y los cambios de
`entity_id`, y elimina `CONN_CLASS_LOCAL_PUSH`. Las dependencias siguen siendo
`python-dateutil==2.9.0.post0` y `pytz==2026.6`; HA aporta `aiohttp`.

## Pruebas y límites

`tests/ownd` contiene pruebas independientes de las tres partes del protocolo:
vectores de autenticación clásica/SHA-1/SHA-256, secuencias rechazadas, cierres,
cancelación, tiempos máximos, envíos concurrentes, NACK/EOF, SSDP, SOAP, XML y
límites de recursos. Se ejercitan todas las familias de eventos implementadas,
sus propiedades, comandos con tramas esperadas, años bisiestos, cambios de zona
y 500 mutaciones deterministas de una trama de consumo.

La medición local de esta revisión cubre el 89% de las sentencias de OWNd;
el informe de cobertura se recalcula en cada ejecución de la matriz de HA.
Las pruebas usan flujos y transportes simulados. No prueban todos los modelos
y firmwares físicos ni demuestran ausencia de cualquier defecto. No se ha
modificado Home Assistant ni enviado comandos al gateway de la instalación.
La comprobación física queda para una instalación posterior autorizada.

## Referencias de protocolo

- [Documentación oficial de Legrand](https://developer.legrand.com/Documentation/pdf-documentation/)
- [Negociación SHA/HMAC](https://developer.legrand.com/uploads/2019/12/Hmac.pdf)
- [WHO 1: iluminación](https://developer.legrand.com/uploads/2019/12/WHO_1.pdf)
- [WHO 2: automatización](https://developer.legrand.com/uploads/2019/12/WHO_2.pdf)
- [WHO 4: termorregulación](https://developer.legrand.com/uploads/2019/12/WHO_4.pdf)
- [WHO 7: vídeo](https://developer.legrand.com/uploads/2019/12/WHO_7.pdf)
- [WHO 13: gestión del gateway](https://developer.legrand.com/uploads/2019/12/WHO_13.pdf)
- [WHO 18: energía](https://developer.legrand.com/uploads/2019/12/WHO_18.pdf)
- [WHO 25: CEN y contactos](https://developer.legrand.com/uploads/2019/12/WHO_25.pdf)
