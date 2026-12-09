# MyHOME
MyHOME-bticino integration for Home-Assistant modificado por @carferrer

Original proyect https://github.com/anotherjulien/MyHOME/issues from https://github.com/anotherjulien

## Installation
Requires Home Assistant **2026.11.0 or newer**. Compatibility tests run against
Home Assistant **2026.11.0 and 2026.12.0**, using Python 3.14.

OWNd is included in `custom_components/myhome/ownd` and maintained in this
repository. HACS and release ZIP installations no longer depend on the separate
`myhome-OWNd` repository. The original license and source commit are recorded in
[`ownd/NOTICE.txt`](custom_components/myhome/ownd/NOTICE.txt). Standard Python
dependencies `python-dateutil` and `pytz` are still installed automatically;
`aiohttp` is supplied by Home Assistant.

The bundled protocol has regression tests for authentication, connection cleanup,
discovery, malformed messages and command encoding. See the
[OWNd review](docs/ownd-review.md) for fixes, protocol references and validation
limits. CI treats deprecation warnings originating in this integration or its
bundled protocol as errors on both supported Home Assistant versions.

The integration is able to install the gateway via the Home-Assistant graphical user interface, configuring the different devices needs to be done in YAML files however.

Some common gateways should be auto-discovered, but it is still possible to force the inclusion of a gateway not discovered. One limitation however is that the gateway needs to be in the same network as your Home-Assistant instance.

Connection failures are retried with a delay increasing from 1 to 60 seconds.
Authentication failures wait 60 seconds between attempts. Unloading the
integration cancels pending connections and retries. Commands whose confirmation
was lost are not replayed automatically, since the gateway may have executed them.
If the connection is already closed before a command is written, that command is
retained while reconnecting and sent before the worker takes its next queued item.
The check cannot eliminate a connection loss that occurs during or after writing;
those commands still have an uncertain outcome and are not replayed.

Upgrades and reloads retain existing registry identifiers, entity IDs and names,
including user customizations and disabled entities. Startup does not delete
registry entries absent from the YAML or rewrite legacy identifiers. Removing a
device from YAML leaves its registry records available for explicit cleanup in
Home Assistant. Keep the existing configuration entry and YAML when upgrading.

## BEWARE

If you've been using this integration in version 0.8 and prior, configuration structure has changed and you need to create and populate the appropriate config file. See below for instructions.


## Configuration and use

- Binary sensors require an explicit `class`, such as `door` or `motion`.
- `start_sending_instant_power` accepts a duration from 1 to 255 minutes;
  omitting it uses 60 minutes.
- Climate entities with `fan: true` require a zone from 1 to 99 and a device
  supporting OpenWebNet fan-coil speed control. Modes are `auto`, `low`,
  `medium`, `high`, and `off`. The displayed mode follows gateway reports.

Please find the [configuration](https://github.com/anotherjulien/MyHOME/wiki/Configuration) on the project's wiki!  
[Advanced uses](https://github.com/anotherjulien/MyHOME/wiki/Advanced-uses) are also listed in the wiki.

## Release versioning

For releases after `2026.12.02`, use the publication date in Europe/Madrid as
`YYYY.MM.DD` for both the Git tag and `manifest.json` version. The first release
of a day has no suffix; further releases that day use `YYYY.MM.DD.01`,
`YYYY.MM.DD.02`, and so on. For example: `2026.12.09`, `2026.12.09.01`.
Previously published versions keep their existing tags.
