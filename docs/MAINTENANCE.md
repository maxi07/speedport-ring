# Migration und Fehlersuche

## Vor einem Update

Im Wartungsfenster nur den Sidecar stoppen. Bestehende HA-Einträge und Entitäts-IDs behalten:

```sh
cd ~/berghof-homeassistant
BACKUP="$HOME/speedport-ring-backup-$(date +%Y%m%d-%H%M%S)"
install -d -m 700 "$BACKUP"
cp docker-compose.yml "$BACKUP/"
docker compose stop -t 30 speedport-ring-sip
docker compose stop homeassistant
sudo tar -czf "$BACKUP/homeassistant_config.tar.gz" -C homeassistant_config .
sudo chmod 600 "$BACKUP/homeassistant_config.tar.gz"
docker compose start homeassistant
```

Das alte Image vor Überschreiben unter einem eigenen Backup-Tag festhalten. Die Sicherung enthält vertrauliche Zugangsdaten. Das HA-Konfigurationsvolume konsistent sichern und `.storage` nicht manuell bearbeiten.

## Manuelle Installation aktualisieren

Den alten Integrationsordner in die Sicherung verschieben und vollständig ersetzen, nicht über alte Dateien kopieren:

```sh
docker compose stop homeassistant
sudo mv homeassistant_config/custom_components/speedport_ring "$BACKUP/integration"
sudo cp -a "$HOME/services/speedport-ring/custom_components/speedport_ring" \
  homeassistant_config/custom_components/
docker compose start homeassistant
```

Bei einer Marketplace-Installation deren Updatefunktion verwenden. Neuere Releases benötigen HA 2026.12.0 oder neuer; Home Assistant zuerst aktualisieren.

## Vom manuellen Relay zur HA-Verwaltung

Den bestehenden Relay-Eintrag in HA **Neu konfigurieren**, IP-Telefon-Zugangsdaten eintragen und speichern. Token und Entitäts-IDs bleiben erhalten. Nur beim Sidecar:

- `SPEEDPORT_MANAGED_CONFIG: /run/speedport_ring/config.json` hinzufügen.
- Alte `sip.json`-/Token-Mounts durch den read-only Verzeichnis-Mount `./homeassistant_config/speedport_ring_sidecar` nach `/run/speedport_ring` ersetzen.
- Bestehende HTTPS-Einstellungen und den öffentlichen Zertifikats-Mount behalten.

Konfiguration/HTTPS prüfen, Sidecar auf den neuen Release bauen und neu erstellen. Alte Secret-Dateien erst nach erfolgreichem Test geschützt in der Rückwegsicherung aufbewahren.

Direkte SIP-Einträge müssen vor der neuen Sidecar-Einrichtung entfernt werden. `sip_doorbell` deaktiviert lassen. Keinen zweiten Client mit demselben Telefonkonto starten.

## Vom 0.4.0-Mount mit Eintrags-ID

Sidecar stoppen, HA-Integration aktualisieren und HA neu starten. Sie schreibt den festen Pfad automatisch und entfernt die alte entry-spezifische Konfigurationsdatei. Den Mount `.../speedport_ring_sidecar/ENTRY_ID` durch `.../speedport_ring_sidecar` ersetzen. Zugangsdaten müssen nicht erneut eingegeben werden; Eintrag nicht löschen.

## Datensparsame Prüfung

```sh
docker exec homeassistant python3 -c 'from pathlib import Path; print("Managed configuration:", Path("/config/speedport_ring_sidecar/config.json").is_file())'
docker compose run --rm --no-deps --pull never --entrypoint python3 \
  speedport-ring-sip -c 'import relay; relay.read_configuration(); relay.check_ha_connection(); print("OK")'
docker compose logs --tail=80 speedport-ring-sip
```

Der Prüfaufruf zeigt keine Geheimnisse und registriert kein SIP-Telefon. Bei ungültiger Konfiguration beendet der laufende Sidecar seine SIP-Sitzung ausdrücklich; es gibt keinen stillen Rückfall auf alte Zugangsdaten.

| Fehler | Prüfen |
|---|---|
| Bind-Quelle fehlt | HA-Einrichtung gespeichert? Richtiger Hostpfad? Keine `ENTRY_ID`-Platzhalter und keinen leeren Ersatzordner anlegen. |
| `PermissionError` | HA benötigt UID 0 oder 65532; erzeugte Datei muss UID 65532 und Modus 600 haben. Nicht world-readable machen. |
| SIP `403` nach Digest | IP-Telefon-Passwort, Authentifizierungsname und doppelte Clients prüfen. Anmeldung stoppt bis zur Neukonfiguration oder zum Neustart. |
| SIP-Timeout | DNS/Routeradresse, LAN und freien SIP-Port prüfen. |
| Anmeldung, aber kein Klingeln | Eingehende Rufnummernzuordnung am Speedport prüfen. |
| HTTP `000`, HTTPS erreichbar | Sidecar-URL auf HTTPS einstellen, nicht das produktive HA auf HTTP umstellen. |
| `SSLCertVerificationError` | Zertifikatsname, Gültigkeit, Truststore und öffentliche Zertifikatsdatei prüfen; keine unsichere Abschaltung. |
| HA-Webhook `403` | Bei absichtlich leerem JSON erwartet. Bei echten Snapshots stimmen interne Tokens nicht überein. |

## Rückweg

Neuen Sidecar stoppen, alten Integrationsordner, Compose-Datei und gesichertes Image wiederherstellen; HA neu starten. Für den alten manuellen Modus auch die geschützten Secret-Dateien und ihre Mounts zurückstellen. Der interne Token bleibt bei Migration gleich.

Ein Code-Rollback entfernt neu in HA gespeicherte Zugangsdaten nicht. Für einen vollständigen Konfigurations-Rollback die konsistente HA-Sicherung verwenden, dabei spätere HA-Änderungen berücksichtigen. Keine globale Docker-Abschaltung und kein Git-Reset nötig.
