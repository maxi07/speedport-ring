# Speedport Anrufereignisse für Home Assistant (Teststand)

Eigene Home-Assistant-Integration mit Formular, UDP-SIP-Registrierung am Speedport und `event`-Entität für eingehende `INVITE`-Klingelsignale. Grundlage ist der SIP-Client von CReimer/sip-doorbell (siehe LICENSE). Der erfolgreiche Mac-Test mit `Expires: 3600`, MD5/qop=auth und separatem Authentifizierungsnamen ist in der Registrierungsanfrage berücksichtigt. **Noch kein Live-Test auf kiosk und kein bestätigter Klingeltest.**

## Installation

1. Den bestehenden `sip_doorbell`-Eintrag in HA **deaktiviert lassen**. Keinen zweiten Client parallel mit demselben IP-Telefon anmelden. Die Mac-Registrierung vom 11.10.2026 14:06 UTC forderte 3600 s an; mindestens bis zum Ablauf bzw. bis zur expliziten Abmeldung warten. Der Registrar kann eine abweichende Gültigkeit gewähren.
2. Nur `custom_components/speedport_ring` in `<HA-Konfigurationsverzeichnis>/custom_components/speedport_ring` kopieren. Nicht `sip_doorbell` überschreiben. HA neu starten.
3. Einstellungen → Geräte & Dienste → Integration hinzufügen → **Speedport Anrufereignisse**. Formular: Registrar `speedport.ip`, Port `5060`, SIP-Kennung `**71`, Authentifizierungsname `nutzer-1@speedport.ip`, Passwort des **IP-Telefons** (nicht Router-Passwort), lokaler UDP-Port `5062` (nur wenn frei). Kein `sip:` vor die Kennung setzen.
4. In HA-Protokollen `SIP registration successful` abwarten. Erst dann einen **echten eingehenden Anruf** an eine diesem IP-Telefon zugewiesene Rufnummer tätigen. Es sollte eine `event`-Entität mit Ereignistyp `ring` auslösen. Rufnummernzuordnung am Speedport ist Voraussetzung; ein Test der Registrierung allein beweist keinen eingehenden Anruf.
5. In Automationen den Auslöser **Entität → Ereignis** für diese Entität und `ring` wählen. Die Entität ist nur bei erfolgreicher Registrierung verfügbar. Für Blink-Licht eine feste Anzahl Wiederholungen und abschließendes Einschalten nutzen; keine unendliche Schleife.

Home Assistant im Docker-Bridge-Netz bewirbt im SIP-Contact ggf. `172.17.*`; eingehende Router-Anrufe werden dann nicht zuverlässig zugestellt. Host-Netz oder eine anderweitig geprüfte erreichbare SIP-Adresse ist für den Anruf-Livetest nötig. Änderungen am HA-Netzwerk nur nach Prüfung anderer Dienste/Ports, keine Router-Portfreigabe. Der Client signalisiert `100 Trying` und `180 Ringing`, nimmt keinen Audioanruf an. Call-Attribute können Rufnummern enthalten und sollten nicht in öffentliche Protokolle kopiert werden.

## Lokale Tests

`python3 tests/test_speedport.py` (mit Home-Assistant-Modulattrappen für SIP-Protokoll; ersetzt keinen HA-Start oder Speedport-Livetest).
