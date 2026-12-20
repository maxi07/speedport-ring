<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/speedport_ring/brand/dark_logo@2x.png">
  <img src="custom_components/speedport_ring/brand/logo@2x.png" alt="Speedport Ring" width="325">
</picture>

# Speedport Ring

Telefonklingeln als Auslöser und Status in Home Assistant. Ein kleiner SIP-Sidecar registriert sich als zusätzliches IP-Telefon am Speedport, **ohne Anrufe anzunehmen**. SIP-Zugangsdaten verwaltest du in HA; weder Token-Eingabe noch Änderungen an `configuration.yaml` sind nötig.

**Praxiserprobt mit Telekom Speedport Smart 4 und Home Assistant in Docker mit HTTPS.** Der bestätigte Hardwaretest lief mit HA 2026.10.0; diese Veröffentlichung benötigt **HA 2026.12.0 oder neuer**. Einrichtung, Übersetzungen, Entitäten und Migration werden gegen 2026.12.0 und die neueste stabile Version geprüft.

| Entität | Zweck |
|---|---|
| **Klingelt** (`binary_sensor`) | `on` während des Klingelns, `off` nach Anrufende |
| **Eingehender Anruf** (`event`) | Ein `ring`-Ereignis pro Anruf |

Ohne SIP-Anmeldung oder Heartbeat sind die Entitäten `unavailable`. Der Sidecar überträgt keine Rufnummern an HA. Kein Audio, RTP oder Router-Portforwarding.

## Voraussetzungen

Linux-Rechner im selben LAN wie der Speedport, Docker Compose und HA mit UID **0 oder 65532**. Die Anleitung ist für **Home Assistant Container** mit vorhandenem Konfigurationsvolume und erreichbarem Port 8123. HA und go2rtc bleiben unverändert; nur der Sidecar verwendet Host-Netzwerk. HA OS ist mit dieser Docker-Compose-Anleitung nicht abgedeckt.

Am Speedport unter **Telefonie → IP-Telefonanlage** ein eigenes IP-Telefon anlegen und die gewünschten **eingehenden Rufnummern** zuweisen. SIP-Kennung, Authentifizierungsname und IP-Telefon-Passwort verwenden, nicht den Router- oder Telekom-Login. Kein zweiter SIP-Client darf dasselbe Konto verwenden.

## Installation

### 1. Integration installieren

Ab HA 2026.11: **Einstellungen → Marketplace**. Das öffentliche Repository `maxi07/speedport-ring` als benutzerdefiniertes Repository der Kategorie **Integration** hinzufügen und installieren. Bei älterem HACS heißt der Eintrag **Benutzerdefinierte Repositories**. Die separate Sidecar-Installation ist weiterhin nötig.

[![Im Marketplace öffnen](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=maxi07&repository=speedport-ring&category=integration)

Alternativ `custom_components/speedport_ring` nach `<HA-Konfiguration>/custom_components/` kopieren. Bei Updates HA neu starten.

### 2. Telefonkonto in HA einrichten

**Einstellungen → Geräte & Dienste → Integration hinzufügen → Speedport Ring → Telefonkonto einrichten.**

Routeradresse (z. B. `speedport.ip`), tatsächliche SIP-Kennung, Authentifizierungsname, Passwort und freien UDP-Port (Standard `5062`) eintragen. HA erzeugt `/config/speedport_ring_sidecar/config.json` automatisch. Die Datei ist nur für Sidecar-UID 65532 lesbar; keine Tokens oder Eintrags-IDs in Compose kopieren.

### 3. Sidecar bereitstellen

Die folgenden Befehle nach Veröffentlichung des Releases auf dem Docker-Rechner ausführen. `HA_DIR` an dein bestehendes Compose-Verzeichnis anpassen:

```sh
HA_DIR="$HOME/berghof-homeassistant"
REPO="$HOME/services/speedport-ring"
mkdir -p "$HOME/services"
git clone --branch 0.5.0 https://github.com/maxi07/speedport-ring.git "$REPO"
```

**Nur diesen Dienst** unter `services:` in der bestehenden Compose-Datei ergänzen. `homeassistant`, go2rtc und andere Dienste nicht ändern:

```yaml
  speedport-ring-sip:
    build:
      context: ../services/speedport-ring
      dockerfile: sidecar/Dockerfile
    image: speedport-ring-sip:0.5.0
    network_mode: host
    restart: unless-stopped
    stop_grace_period: 30s
    read_only: true
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    environment:
      SPEEDPORT_MANAGED_CONFIG: /run/speedport_ring/config.json
      SPEEDPORT_HA_URL: http://127.0.0.1:8123/api/webhook/speedport_ring
    volumes:
      - type: bind
        source: ./homeassistant_config/speedport_ring_sidecar
        target: /run/speedport_ring
        read_only: true
        bind:
          create_host_path: false
```

`source` an den bereits vorhandenen Hostpfad deines HA-Konfigurationsvolumes anpassen. Ein vollständiges Beispiel liegt in [sidecar/compose.example.yaml](sidecar/compose.example.yaml).

**Bei HTTPS** die URL auf `https://127.0.0.1:8123/api/webhook/speedport_ring` ändern und `SPEEDPORT_HA_TLS_SERVER_NAME` auf den gültigen Zertifikatsnamen setzen. Nur bei privater CA/selbstsigniertem Zertifikat zusätzlich:

```yaml
    environment:
      SPEEDPORT_MANAGED_CONFIG: /run/speedport_ring/config.json
      SPEEDPORT_HA_URL: https://127.0.0.1:8123/api/webhook/speedport_ring
      SPEEDPORT_HA_TLS_SERVER_NAME: kiosk.local
      SPEEDPORT_HA_CA_FILE: /run/certs/ha-ca.pem
    # Zusätzlich zu dem vorhandenen Konfigurations-Mount:
    # - ./speedport_ring_certs/ha-ca.pem:/run/certs/ha-ca.pem:ro
```

Die öffentliche Zertifikatsdatei aus einer **bereits vertrauenswürdigen lokalen Datei** erzeugen; den Beispielpfad ersetzen:

```sh
cd "$HA_DIR"
sudo install -d -m 755 speedport_ring_certs
sudo openssl x509 -in ssl/fullchain.pem -out speedport_ring_certs/ha-ca.pem
sudo chmod 644 speedport_ring_certs/ha-ca.pem
```

Den auskommentierten zusätzlichen Mount unter `volumes:` einsetzen. Niemals `privkey.pem` mounten oder die Zertifikatsprüfung abschalten. Die Verbindung bleibt auf Loopback; der TLS-Name wird nicht per DNS aufgelöst.

### 4. Bauen und testen

```sh
cd "$HA_DIR"
docker compose config --quiet
docker compose build speedport-ring-sip
docker compose run --rm --no-deps --pull never --entrypoint python3 \
  speedport-ring-sip -c 'import relay; relay.read_configuration(); relay.check_ha_connection(); print("Konfiguration und HA-Verbindung OK")'
docker compose up -d --no-deps --no-build --pull never speedport-ring-sip
docker compose logs --tail=80 speedport-ring-sip
```

Falls Bake eine Dateifreigabe verlangt, statt des Build-Befehls:

```sh
docker compose build --print speedport-ring-sip \
  | docker buildx bake -f - --allow "fs.read=$REPO" --load speedport-ring-sip
```

Erwartet: `SIP registration successful`. Einen echten eingehenden Anruf testen: **Klingelt → on**, Ereignis `ring`, `Ring forwarded; HA status=204`. Nach Auflegen/Annehmen an einem anderen Telefon: **off**. Eine Automation kann auf den Binärsensor-Zustand `on` reagieren; tatsächliche Entitäts-ID in HA auswählen.

## Betrieb und Updates

Zugangsdaten über **Neu konfigurieren** ändern. Der Sidecar meldet sich innerhalb etwa fünf Sekunden kontrolliert neu an; Änderungen unterbrechen einen laufenden Klingelvorgang. Der Ereigniszeitstempel bleibt nach Auflegen stehen — für den laufenden Status den Binärsensor verwenden.

Vor Updates HA-Konfiguration und Sidecar-Image sichern. Integration und Sidecar auf denselben Release-Stand aktualisieren; bestehende HA-Einträge **nicht löschen**. Für alte manuelle Sidecars und den 0.4.0-Pfad siehe [Migration und Fehlersuche](docs/MAINTENANCE.md).

`403` nach SIP-Digest: IP-Telefon-Zugangsdaten und doppelte Clients prüfen. HTTP-Status `000`/leere Antwort bei funktionierendem HTTPS: falsches Protokoll. Zertifikatsfehler nicht umgehen. Nach etwa 50 Sekunden ohne Sidecar-Heartbeat wird HA unverfügbar; Anrufe während längerer HA-Ausfälle können verloren gehen. Anrufe werden spätestens nach zwei Minuten aus dem Klingelstatus entfernt.

**HA-Backups enthalten die SIP-Zugangsdaten.** Dieses Projekt ist unabhängig von Telekom und Home Assistant. Apache-2.0; Teile des SIP-Clients basieren auf CReimer/sip-doorbell, siehe [NOTICE](NOTICE).
