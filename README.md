# Speedport Anrufereignisse für Home Assistant

Ein zusätzliches IP-Telefon am Speedport meldet eingehende Anrufe an Home Assistant:

- **Anruf** (`event`): ein Ereignis vom Typ `ring` pro eingehendem Anruf.
- **Klingelt** (`binary_sensor`): `on` während mindestens ein Anruf klingelt, anschließend `off`. Bei fehlender SIP-Anmeldung oder ausgefallenem Sidecar ist die Entität `unavailable`, nicht irreführend `off`.

Der Client antwortet mit `100 Trying` und `180 Ringing`, **nimmt keinen Anruf an** und benötigt weder Audio noch RTP. `CANCEL` (auch beim Annehmen an einem anderen Telefon), `BYE` und ein Sicherheits-Timeout von zwei Minuten beenden den Klingelstatus. Wiederholte SIP-Pakete lösen keinen zweiten Klingelauslöser aus.

## Docker-Aufbau für den Raspberry Pi

```text
Speedport -- SIP/UDP im LAN --> speedport-ring-sip (Host-Netz)
                                     |
                      token-geschützter HTTP(S)-Webhook
                      127.0.0.1:8123/api/webhook/speedport_ring
                                     |
                    Home Assistant (bestehendes Bridge-Netz)
```

**Die bestehende Home-Assistant-Konfiguration bleibt unverändert:** kein Wechsel von `network_mode`, kein neues HA-Image, keine Änderung an `configuration.yaml`, `ports`, Audio-Geräten oder `go2rtc`. Nur die Custom Integration installieren, HA neu starten und den Eintrag über die Oberfläche anlegen. Der Sidecar verwendet die bereits vorhandene Portzuordnung `8123:8123`. Keine Router-Portfreigabe und kein zusätzlicher HTTP-Port.

**Ab 0.4.0 werden die IP-Telefon-Zugangsdaten direkt in HA verwaltet.** Der interne Verbindungstoken wird automatisch erzeugt bzw. bei Migration beibehalten, nicht mehr manuell eingegeben. HA stellt nur die benötigten Daten in einem geschützten Unterordner bereit; der Sidecar bindet diesen read-only ein. Die bisherigen manuell konfigurierten Sidecars bleiben kompatibel.

Der frühere Sidecar-Ansatz befindet sich auf `feat/host-sip-sidecar`; diese Version ergänzt insbesondere den laufenden Klingelstatus und ersetzt die damaligen Heartbeats. **Sidecar und Integration zusammen aktualisieren**, da das Nachrichtenformat geändert wurde. Nur ein Sidecar darf das verwendete IP-Telefon-Konto anmelden.

## Produktivstand 0.4.1: HA verwaltet die Zugangsdaten

### Voraussetzungen

HA läuft als UID **0** (bei der beschriebenen Docker-Installation bestätigt) oder **65532**. Die erzeugte Datei und ihr eigener Ordner gehören UID/GID 65532, mit Datei-Modus `600` und Ordner-Modus `700`. Es werden weder das gesamte HA-Konfigurationsvolume noch dessen `.storage`-Dateien in den Sidecar eingebunden.

Das IP-Telefon muss am Speedport angelegt und den eingehenden Rufnummern zugewiesen sein. SIP und Zertifikatsvertrauen bleiben im Sidecar; der HA-Bridge-Container muss den Router nicht per SIP erreichen können.

### Einen funktionierenden 0.3.0-Relay-Eintrag migrieren

1. Im Wartungsfenster Compose, vorhandene Secret-Dateien, Sidecar-Image und HA-Konfigurationsvolume sichern. Alten Sidecar stoppen. Während der Migration keine Blinklicht-Automation aktiv lassen.
2. Den neuen Projektstand in einem separaten Checkout bereitstellen, ohne den bisherigen Checkout zurückzusetzen. Für Produktion einen geprüften vollständigen Commit-SHA verwenden und den SHA notieren; nicht unbeaufsichtigt die wechselnde PR-Spitze aktualisieren.
3. Den alten Integrationsordner aus `homeassistant_config/custom_components/speedport_ring` in die Sicherung verschieben und den neuen **vollständig** einsetzen. HA neu starten. **Den bestehenden Relay-Eintrag nicht löschen.**
4. In HA beim bestehenden Speedport-Eintrag **Neu konfigurieren** wählen und Registrar, SIP-Kennung, Authentifizierungsname, IP-Telefon-Passwort und lokalen Port eintragen. Speichern. Die Entitäts-IDs und der interne Token bleiben erhalten. Alte `sip.json`-/Token-Dateien werden nicht mehr automatisch geändert.
5. HA erzeugt `/config/speedport_ring_sidecar/config.json`. Der Ordner ist für alle Installationen gleich; weder interne Eintrags-IDs noch Tokens werden in Compose eingetragen. Ohne Geheimnisse prüfen:

```sh
docker exec -i homeassistant python3 - <<'PY'
from pathlib import Path

print("Verwaltete Konfiguration vorhanden:",
      Path("/config/speedport_ring_sidecar/config.json").is_file())
PY
```

6. Ausschließlich beim Sidecar die beiden alten Secret-Mounts durch **einen Verzeichnis-Mount** ersetzen. Die bestehenden HTTPS-Variablen und den öffentlichen Zertifikats-Mount behalten:

```yaml
environment:
  SPEEDPORT_MANAGED_CONFIG: /run/speedport_ring/config.json
  SPEEDPORT_HA_URL: https://127.0.0.1:8123/api/webhook/speedport_ring
  SPEEDPORT_HA_TLS_SERVER_NAME: kiosk.local
  SPEEDPORT_HA_CA_FILE: /run/certs/ha-ca.pem
volumes:
  - type: bind
    source: ./homeassistant_config/speedport_ring_sidecar
    target: /run/speedport_ring
    read_only: true
    bind:
      create_host_path: false
  - ./speedport_ring_certs/ha-ca.pem:/run/certs/ha-ca.pem:ro
```

`kiosk.local`/Zertifikatsdatei durch die bereits funktionierenden Werte ersetzen. Diese TLS-Einstellungen sind installationsabhängig, aber keine geheimen Zugangsdaten. Der Konfigurations-Mount enthält keinen individuellen Platzhalter. `create_host_path: false` verhindert, dass Docker bei einem falschen Pfad unbemerkt einen leeren Ordner anlegt. **Nicht nur `config.json` einzeln mounten:** HA ersetzt die Datei atomar, was bei einem einzelnen Datei-Mount nicht zuverlässig sichtbar wäre.

7. Nur den Sidecar bauen, Konfiguration/HTTPS prüfen und neu erstellen:

```sh
cd ~/berghof-homeassistant
docker compose config --quiet
docker compose build speedport-ring-sip
docker compose run --rm --no-deps --entrypoint python3 speedport-ring-sip \
  -c 'import relay; relay.read_configuration(); relay.check_ha_connection(); print("HA-Konfiguration und HTTPS geprueft")'
docker compose up -d --no-deps --force-recreate speedport-ring-sip
docker compose logs --tail=80 speedport-ring-sip
```

Der Prüfaufruf zeigt keine Geheimnisse und registriert noch kein SIP-Telefon. Erwartet: `SIP registration successful`, HA **Klingelt = off**, beim echten Anruf **on** und `ring`, anschließend **off**.

Wenn Docker Compose beim Build `additional privileges requested` meldet, hat Docker Bake den außerhalb des Compose-Verzeichnisses liegenden Quellordner noch nicht freigegeben. Zuerst prüfen, dass nur beim Sidecar `build.context: ../services/speedport-ring-0.4.1` und `image: speedport-ring-sip:0.4.1` gesetzt sind. Dann ausschließlich diesen Quellordner freigeben und das Image lokal laden:

```sh
docker compose build --print speedport-ring-sip \
  | docker buildx bake -f - \
      --allow "fs.read=$HOME/services/speedport-ring-0.4.1" \
      --load speedport-ring-sip
docker image inspect speedport-ring-sip:0.4.1 --format '{{.Id}}'
```

Kein `fs.read=*` oder pauschaler Zugriff auf das Home-Verzeichnis. Solange der Build fehlschlägt, existiert das neue Image nicht; `docker compose run` kann dann einen Pull bzw. erneuten Build versuchen. Erst nach erfolgreichem Image-Build die Prüfung und den Start ausführen.

### Neue Einrichtung und spätere Änderungen

Für neue Einträge in HA **SIP-Sidecar mit Zugangsdaten in Home Assistant** wählen. Die Eingabe umfasst keine Token-Felder. Danach den erzeugten Ordner wie oben mounten. Im HA-Formular werden die Werte geprüft, nicht die tatsächliche SIP-Anmeldung: erst der Sidecar meldet den Erfolg.

Beim Update von 0.4.0 den Sidecar stoppen und die HA-Integration aktualisieren/neustarten. HA schreibt den festen Pfad automatisch aus dem bestehenden Eintrag und entfernt die alte entry-spezifische Konfigurationsdatei. Den bisherigen Mount mit Eintrags-ID durch den festen Ordner-Mount ersetzen; den Eintrag nicht löschen und Zugangsdaten nicht erneut eingeben. Der interne Token bleibt gleich.

Zugangsdaten später über **Neu konfigurieren** ändern. Innerhalb ungefähr fünf Sekunden bemerkt der Sidecar die Änderung, meldet die alte SIP-Sitzung ab und startet die neue. Das unterbricht einen laufenden Klingelvorgang; Änderungen möglichst im Ruhezustand durchführen. Keine Container-Neuerstellung nötig, solange Pfad und TLS-Einstellungen gleich bleiben. Fehlerhafte neue Zugangsdaten werden nicht still durch alte ersetzt.

Bei Entfernen/Deaktivieren des HA-Eintrags wird die erzeugte Datei gelöscht. Der Sidecar beendet die SIP-Sitzung und wartet auf eine gültige Konfiguration. Beim normalen HA-Neustart bleibt die Konfiguration dagegen verfügbar. Eine beschädigte, fehlende oder zu offen lesbare Datei beendet die Sitzung ebenfalls und wird ausdrücklich protokolliert.

### Dauerbetrieb, Sicherung und Rückweg

Nach dem Migrationstest beim Sidecar `restart: unless-stopped`, `stop_grace_period: 30s`, `read_only: true`, `cap_drop: [ALL]` und `security_opt: ["no-new-privileges:true"]` verwenden. Der nicht privilegierte Benutzer ist im Dockerfile festgelegt. Den Build-Kontext auf einen dauerhaften Checkout außerhalb `scratch` umstellen und einen geprüften Commit sowie das dazugehörige Image festhalten. Beispiel für eine lokale Image-Version:

```sh
docker image tag speedport-ring-sip:local speedport-ring-sip:0.4.1
```

Danach `image: speedport-ring-sip:0.4.1` in Compose setzen. Ein lokaler Tag allein ersetzt keine Sicherung des Images/Quellstands und kann überschrieben werden. Ein Commit-SHA ist keine Behauptung, dass eine GitHub-Release oder ein Git-Tag bereits existiert. Das Compose-Beispiel erlaubt einen anderen Quellpfad über die nicht geheime Variable `SPEEDPORT_SOURCE`; SIP-Zugangsdaten gehören weiterhin ausschließlich ins HA-Formular.

HA-Backups enthalten jetzt SIP-Zugangsdaten sowohl im HA-Eintrag als auch in der erzeugten Datei. Das ist keine zusätzliche Verschlüsselung; diese Backups vertraulich behandeln. Öffentliches TLS-Zertifikat und Container-Einstellungen getrennt sichern. Alte manuelle Secret-Dateien erst nach erfolgreicher Migration aus dem aktiven Deployment entfernen und geschützt in der Rückwegsicherung aufbewahren.

Rückweg: Sidecar stoppen, alten Integrationsordner und Compose/Secret-Mounts samt altem Image wiederherstellen. Der interne Token bleibt bei Migration unverändert, damit der alte manuelle Relay-Modus wieder funktioniert. Der HA-Eintrag enthält dabei weiterhin die neu eingegebenen Zugangsdaten; für deren vollständiges Zurücksetzen die konsistente HA-Konfigurationssicherung nutzen, nicht `.storage` manuell bearbeiten.

Vor endgültiger Freigabe prüfen: echter Anruf/Annahme/Auflegen, Änderung über die HA-Oberfläche, HA-Neustart, Sidecar-Neustart, automatische Registrierungsverlängerung und zuletzt im Wartungsfenster ein Pi-Neustart. Keine automatische PR-/Git-Aktualisierung im produktiven Betrieb.

## Manuelle Einrichtung (Kompatibilitätsmodus)

Die folgenden Schritte gelten weiterhin für den alten manuellen Relay-Modus. Für neue Produktivinstallationen die HA-Verwaltung oben verwenden.

## 1. Eigenes IP-Telefon im Speedport anlegen

Im lokalen Router-Webinterface (`http://speedport.ip`) unter **Telefonie / IP-Telefonanlage** ein zusätzliches IP-Telefon anlegen; Menübezeichnungen können je nach Modell/Firmware abweichen. Eine interne SIP-Kennung, den Authentifizierungsnamen und ein eigenes Passwort für dieses IP-Telefon notieren. Die vom Router angezeigten Werte verwenden, nicht blind die Beispiele unten übernehmen.

Diesem IP-Telefon die **gewünschten eingehenden Rufnummern** zuweisen. Ohne Zuordnung kann die Anmeldung funktionieren, ohne dass ein Anruf zugestellt wird. Bestehende Telefone und deren Rufnummernzuordnung nicht ersetzen.

Das IP-Telefon-Passwort ist **nicht** das Router-Gerätepasswort oder der Telekom-Login. Der Registrar ist hier der lokale Speedport, **nicht `tel.t-online.de`**. Keine Zugangsdaten, Token, Rufnummern oder SIP-Rohmitschnitte veröffentlichen. Alte direkte `speedport_ring`-/`sip_doorbell`-Einträge deaktivieren; vor dem neuen Relay-Eintrag alte direkte `speedport_ring`-Einträge entfernen.

## 2. Geheimnisdateien lokal auf dem Pi

Im bestehenden Compose-Verzeichnis `~/berghof-homeassistant`:

```sh
cd ~/berghof-homeassistant
install -d -m 700 speedport_ring_secrets
umask 077
openssl rand -hex 32 > speedport_ring_secrets/token
nano speedport_ring_secrets/sip.json
```

In `sip.json` die **tatsächlichen IP-Telefon-Werte** eintragen:

```json
{
  "registrar": "speedport.ip",
  "registrar_port": 5060,
  "username": "**71",
  "auth_username": "nutzer-1@speedport.ip",
  "password": "HIER_DAS_IP_TELEFON_PASSWORT_EINTRAGEN",
  "listen_port": 5062
}
```

`**71` und `nutzer-1@speedport.ip` sind nur Beispiele. Port `5062/udp` muss auf dem Pi frei sein. Falls `speedport.ip` nicht aufgelöst wird, die LAN-IP des Routers als `registrar` verwenden; den vom Speedport vorgegebenen Authentifizierungsnamen dabei unverändert lassen.

Der Container läuft als UID/GID `65532`, ohne Root-Rechte. Die einzeln eingebundenen Secret-Dateien müssen für diese UID lesbar sein:

```sh
sudo chown 65532:65532 speedport_ring_secrets/sip.json speedport_ring_secrets/token
sudo chmod 600 speedport_ring_secrets/sip.json speedport_ring_secrets/token
```

Das Verzeichnis bleibt für deinen Benutzer zugänglich und sonst geschlossen. Zum späteren Ändern der SIP-Datei `sudoedit` verwenden. Das Token mit `sudo cat speedport_ring_secrets/token` **nur lokal** anzeigen und in HA eintragen; nicht in Shell-Befehle, Compose, Git oder Chat kopieren. Die Dateien werden nicht in das Image eingebaut.

## 3. Integration installieren und über die HA-Oberfläche verbinden

Den aktualisierten Projektstand unter `~/scratch/speedport-ring` bereitstellen. Von dort ausschließlich den Integrationsordner in das bestehende HA-Konfigurationsvolume kopieren:

```sh
cd ~/berghof-homeassistant
mkdir -p homeassistant_config/custom_components
cp -R ../scratch/speedport-ring/custom_components/speedport_ring homeassistant_config/custom_components/
docker compose restart homeassistant
```

In HA: **Einstellungen → Geräte & Dienste → Integration hinzufügen → Speedport Anrufereignisse → SIP-Sidecar**. Gerätenamen und das generierte Relais-Token eintragen. **Keine SIP-Zugangsdaten in HA**: sie bleiben nur in der Secret-Datei des Sidecars.

Die Entitäten sind zunächst nicht verfügbar, bis der Sidecar erfolgreich am Speedport registriert ist. Der direkte SIP-Modus bleibt für bestehende Installationen erhalten, ist für diesen Bridge-Aufbau aber nicht geeignet.

## 4. Nur den Sidecar bauen und starten

Deine vorhandene manuelle Service-Definition mit `sidecar/Dockerfile`, Host-Netz und den beiden Secret-Mounts passt weiterhin. `sidecar/compose.example.yaml` zeigt dagegen die neue HA-verwaltete Variante samt Härtung; die Mounts nicht mit dem manuellen Modus vermischen. **Nicht als separate Compose-Datei starten**, sondern nur den passenden Dienst im bestehenden Compose anpassen. Die Dienste `homeassistant` und `go2rtc` unverändert lassen.

**Wenn HA bereits HTTPS nutzt, zuerst die HTTPS-Einstellungen unten setzen.** HTTP an einem HTTPS-Port liefert oft `curl: (52) Empty reply from server` und Status `000`. Ein HTTPS-Webhook mit `403` bei leerem JSON beweist dagegen, dass der Handler erreichbar ist und fehlende Tokens ablehnt. Nicht die produktive HA-Konfiguration auf HTTP umstellen.

```sh
cd ~/berghof-homeassistant
docker compose config --quiet
docker compose build speedport-ring-sip
docker compose up -d --no-deps speedport-ring-sip
docker compose logs --tail=80 speedport-ring-sip
```

Erwartet: `SIP registration successful`. Danach muss **Klingelt = off** erscheinen. Bei einem echten eingehenden Anruf: `Ring forwarded; HA status=204`, Ereignistyp `ring` und **Klingelt = on**. Auflegen bzw. an einem anderen Telefon annehmen: **Klingelt = off**. Der Sidecar selbst darf den Anruf nicht annehmen.

`restart: "no"` während der Erstprüfung beibehalten. Nach erfolgreichem echten Klingeltest nur beim Sidecar auf `restart: unless-stopped` umstellen, damit er nach einem Pi-Neustart automatisch wiederkommt.

### Bestehendes Home Assistant mit HTTPS

Der HTTP-Standard bleibt für bestehende HTTP-Installationen erhalten. Für HTTPS ausschließlich beim **Sidecar** ergänzen:

```yaml
environment:
  SPEEDPORT_HA_URL: https://127.0.0.1:8123/api/webhook/speedport_ring
  SPEEDPORT_HA_TLS_SERVER_NAME: homeassistant.example.local
```

`SPEEDPORT_HA_TLS_SERVER_NAME` muss ein tatsächlich gültiger DNS-Name aus dem Zertifikat sein, beispielsweise der Name, mit dem du HA im Browser öffnest. Bei einem Wildcard-Zertifikat einen passenden konkreten Namen verwenden, nicht `*.example.local`. Wenn das Zertifikat `127.0.0.1` als IP-SAN enthält, kann die Variable entfallen.

Die Verbindung geht weiterhin **ausschließlich an `127.0.0.1`**. Der Name wird nur für TLS/SNI und die Zertifikatsprüfung verwendet, nicht über DNS aufgelöst. Zertifikatskette, Gültigkeit und Name werden geprüft; es gibt keinen unsicheren `verify=false`-Modus, keinen Proxy und keine Weiterleitung des Tokens bei HTTP-Redirects.

Bei einer privaten CA oder einem selbstsignierten Zertifikat zusätzlich ein **vertrauenswürdiges öffentliches** CA-Zertifikat bzw. selbstsigniertes Serverzertifikat bereitstellen. Aus einer vorhandenen vertrauenswürdigen Datei lässt sich nur der öffentliche Zertifikatsteil extrahieren:

```sh
cd ~/berghof-homeassistant
sudo install -d -m 755 speedport_ring_certs
# Den Beispielpfad durch die passende vorhandene CA-/Zertifikatsdatei ersetzen:
sudo openssl x509 -in ./ssl/ha-ca.pem -out speedport_ring_certs/ha-ca.pem
sudo chmod 644 speedport_ring_certs/ha-ca.pem
```

Nicht blind irgendein vom Netzwerk heruntergeladenes Zertifikat als vertrauenswürdig übernehmen. **Keine privaten Schlüssel** in den Sidecar mounten. Im Sidecar-Service dann ergänzen:

```yaml
environment:
  SPEEDPORT_HA_URL: https://127.0.0.1:8123/api/webhook/speedport_ring
  SPEEDPORT_HA_TLS_SERVER_NAME: homeassistant.example.local
  SPEEDPORT_HA_CA_FILE: /run/certs/ha-ca.pem
volumes:
  # Die beiden vorhandenen Secret-Mounts beibehalten, zusätzlich:
  - ./speedport_ring_certs/ha-ca.pem:/run/certs/ha-ca.pem:ro
```

Bei einem Zertifikat einer bereits systemweit vertrauten öffentlichen CA die zusätzliche CA-Datei und den Mount weglassen. Die Variable ersetzt den Standard-Truststore durch die angegebene Datei. Nach Zertifikatswechseln eine kopierte Datei entsprechend aktualisieren und den Sidecar neu erstellen.

Nach dem Image-Build HTTPS und den Handler **ohne Token und ohne SIP-Anmeldung** prüfen:

```sh
docker compose run --rm --no-deps --entrypoint python3 speedport-ring-sip \
  -c 'import relay; relay.check_ha_connection(); print("HA-Verbindung und Webhook geprueft")'
```

Erwartet: `HA-Verbindung und Webhook geprueft`. `SSLCertVerificationError` bedeutet, dass Name, Gültigkeit oder Vertrauenskette nicht passen; nicht mit abgeschalteter Prüfung umgehen. Ein `HTTPError` mit anderem Code als `403` bedeutet, dass der erwartete Handler nicht erreicht wurde.

Nur für die HTTPS-Ergänzung genügt eine bereits installierte HA-Integration **0.3.0**. Die automatische Zugangsdatenverwaltung benötigt Integration und Sidecar ab **0.4.0**; der generische Ordner-Mount benötigt die HA-Integration **0.4.1**.

## 5. Beispiel: Lampe solange es klingelt blinken lassen

In HA eine Automation über die Oberfläche anlegen und im YAML-Editor dieses Beispiel verwenden; **die tatsächlichen Entitäts-IDs** aus HA einsetzen. Es sind keine Einträge in `configuration.yaml` nötig.

```yaml
alias: Telefonklingeln – Flur blinkt
triggers:
  - trigger: state
    entity_id: binary_sensor.speedport_ring_ringing
    to: "on"
actions:
  - action: scene.create
    data:
      scene_id: speedport_ring_lampe_vorher
      snapshot_entities:
        - light.flur
  - repeat:
      while:
        - condition: state
          entity_id: binary_sensor.speedport_ring_ringing
          state: "on"
        - condition: template
          value_template: "{{ repeat.index <= 60 }}"
      sequence:
        - action: light.turn_on
          target:
            entity_id: light.flur
        - delay:
            milliseconds: 500
        - action: light.turn_off
          target:
            entity_id: light.flur
        - delay:
            milliseconds: 500
  - action: scene.turn_on
    target:
      entity_id: scene.speedport_ring_lampe_vorher
mode: single
```

Die Schleife ist auf etwa eine Minute begrenzt und stellt anschließend den vorherigen Lampenzustand wieder her. Keine weiteren Automationen gleichzeitig dieselbe Lampe steuern lassen, wenn dieser Zustand zuverlässig wiederhergestellt werden soll.

Für einen einmaligen Auslöser pro Anruf stattdessen die `event`-Entität verwenden: Ihre Zustandsänderung ist der Ereigniszeitstempel, das Attribut `event_type` ist `ring`. `unknown`/`unavailable` bei Zustandsauslösern ausschließen, damit ein Neustart oder Wiederverbinden nicht als neuer Anruf gilt. **Der Zeitstempel ist kein dauerhafter Klingelstatus.**

## Fehler und Datenschutz

- **`401 → 200`**: normale Digest-Anmeldung. **`403` bzw. erneute `401`/`407` nach Digest**: weitere Anmeldeversuche stoppen bis zum Neustart. IP-Telefon-Konto, Passwort und parallel laufende Clients lokal prüfen; nicht durch automatisches Neustarten kaschieren.
- **Timeout**: Routeradresse, DNS und LAN-Zugriff prüfen. Der Client sendet SIP-UDP-Pakete mit begrenzten Wiederholungen und erneuert die Anmeldung vor der gewährten Ablaufzeit.
- **Anmeldung erfolgreich, kein Klingeln**: eingehende Rufnummernzuordnung am Speedport und freien/erreichbaren lokalen SIP-Port prüfen.
- **HA-Relay `404`/nicht erreichbar**: Integration geladen? Bestehende `8123:8123`-Zuordnung erreichbar? HTTP oder HTTPS muss zum bestehenden HA passen; beide verwenden ausschließlich Loopback.
- **`SSLCertVerificationError`**: TLS-Servername, Zertifikatsgültigkeit und CA-Datei prüfen. Der Webhook-Token wird bei fehlgeschlagener TLS-Prüfung nicht gesendet.
- **HA-Relay `403`**: Token auf dem Pi und im HA-Eintrag müssen identisch sein. Zum Ändern des Tokens den Relay-Eintrag entfernen und neu anlegen.
- **Sidecar endet sofort**: Secret-Dateien, JSON und UID-Dateirechte prüfen. Eine lokale Prüfung ohne SIP-Anmeldung ist möglich: `docker compose run --rm --no-deps --entrypoint python3 speedport-ring-sip -c 'import relay; relay.read_configuration(); print("Konfiguration lesbar und gueltig")'`.

Alle 15 Sekunden wird der aktuelle Zustand gesendet, **auch bei fehlgeschlagener SIP-Anmeldung**. Nach 45 Sekunden ohne gültigen neuen Heartbeat (Prüfung alle 5 Sekunden) wird HA `unavailable`. Kurze HTTP-Fehler werden begrenzt wiederholt; Duplikate lösen keinen zweiten Ring aus. Bei längeren HA-Ausfällen können Anrufereignisse verloren gehen; ein späterer Heartbeat stellt den **aktuellen** Zustand wieder her, ohne einen historischen Anruf zu erfinden.

Der Webhook ist lokal beschränkt und token-geschützt. Übertragen werden nur Zeitpunkt, Sequenz, Registrierungszustand, Anrufanzahl und erlaubte Diagnosefelder — **keine Rufnummern, SIP-Kopfzeilen, Passwörter oder Digest-Werte**. Die HA-Diagnose ist ebenfalls auf erlaubte Felder beschränkt. Der optionale direkte SIP-Modus behält seine bisherigen Anruferattribute; diese können private Rufnummern enthalten.

Stoppen: `docker compose stop speedport-ring-sip`. Dabei wird eine Abmeldung versucht. Bei hartem Absturz kann die alte Registrierung bis zur vom Router gewährten Ablaufzeit bestehen bleiben; keinen zweiten Client mit demselben Konto starten.

## Entwicklungsprüfung und Grenzen

Python 3.13+ für den Sidecar, Home Assistant 2026.10.0 / Python 3.14 für den HA-Smoke-Test:

```sh
python3 -m pip install -r tests/requirements.txt
python3 -m unittest discover -s tests -p 'test_*.py'
# In einer separaten Python-3.14-Testumgebung:
python -m pip install homeassistant==2026.10.0 voluptuous
python -m unittest discover -s tests -p 'ha_smoke.py'
docker build -f sidecar/Dockerfile -t speedport-ring-sip:local .
```

Die Tests benötigen zusätzlich `openssl` und erzeugen temporäre Testzertifikate, keine eingecheckten privaten Schlüssel. Sie prüfen Digest, SIP-Paketwiederholungen, echte lokale UDP→HTTP-Zustellung, HTTPS mit gültigem und ungültigem Zertifikat/Namen, Anrufende, Duplikate, Tokenprüfung, Heartbeat-Ausfall sowie HA-Einrichtung/Entitäten/Entladen. Sie ersetzen **keinen echten Anruf am Speedport oder ein Deployment auf dem Pi**. Das neue IP-Telefon muss dort zuerst angelegt werden. `tests/container_sip_probe.py` ist der ältere einmalige Registrierungsprobe-Code; nicht parallel zum Sidecar verwenden und nicht mit einem Klingeltest verwechseln.

Der Pi und Speedport können in einem anderen Netz als der Entwicklungsrechner stehen. Entwicklung und lokale Simulation benötigen keinen Zugriff auf dieses Zielnetz; Installation, Anmeldung und echter Anruf erfolgen später dort.

Teile des SIP-Clients basieren auf CReimer/sip-doorbell; siehe LICENSE und NOTICE.
