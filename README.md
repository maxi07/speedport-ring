# Speedport Anrufereignisse für Home Assistant (Teststand)

Eigene Home-Assistant-Integration mit Formular, UDP-SIP-Registrierung am Speedport und `event`-Entität für eingehende `INVITE`-Klingelsignale. Grundlage ist der SIP-Client von CReimer/sip-doorbell (siehe LICENSE). Der erfolgreiche Mac-Test mit `Expires: 3600`, MD5/qop=auth und separatem Authentifizierungsnamen ist in der Registrierungsanfrage berücksichtigt. **Auf kiosk wurde ein `401` gefolgt von `403` beobachtet; noch keine erfolgreiche Registrierung und kein bestätigter Klingeltest.**

## Installation

1. Den bestehenden `sip_doorbell`-Eintrag in HA **deaktiviert lassen**. Keinen zweiten Client parallel mit demselben IP-Telefon anmelden. Die Mac-Registrierung vom 11.10.2026 14:06 UTC forderte 3600 s an; mindestens bis zum Ablauf bzw. bis zur expliziten Abmeldung warten. Der Registrar kann eine abweichende Gültigkeit gewähren.
2. Nur `custom_components/speedport_ring` in `<HA-Konfigurationsverzeichnis>/custom_components/speedport_ring` kopieren. Nicht `sip_doorbell` überschreiben. HA neu starten.
3. Einstellungen → Geräte & Dienste → Integration hinzufügen → **Speedport Anrufereignisse**. Formular: Registrar `speedport.ip`, Port `5060`, SIP-Kennung `**71`, Authentifizierungsname `nutzer-1@speedport.ip`, Passwort des **IP-Telefons** (nicht Router-Passwort), lokaler UDP-Port `5062` (nur wenn frei). Kein `sip:` vor die Kennung setzen.
4. In HA-Protokollen `SIP registration successful` abwarten. Erst dann einen **echten eingehenden Anruf** an eine diesem IP-Telefon zugewiesene Rufnummer tätigen. Es sollte eine `event`-Entität mit Ereignistyp `ring` auslösen. Rufnummernzuordnung am Speedport ist Voraussetzung; ein Test der Registrierung allein beweist keinen eingehenden Anruf.
5. In Automationen den Auslöser **Entität → Ereignis** für diese Entität und `ring` wählen. Die Entität ist nur bei erfolgreicher Registrierung verfügbar. Für Blink-Licht eine feste Anzahl Wiederholungen und abschließendes Einschalten nutzen; keine unendliche Schleife.

Home Assistant im Docker-Bridge-Netz bewirbt im SIP-Contact ggf. `172.17.*`; eingehende Router-Anrufe werden dann nicht zuverlässig zugestellt. Host-Netz oder eine anderweitig geprüfte erreichbare SIP-Adresse ist für den Anruf-Livetest nötig. Änderungen am HA-Netzwerk nur nach Prüfung anderer Dienste/Ports, keine Router-Portfreigabe. Der Client signalisiert `100 Trying` und `180 Ringing`, nimmt keinen Audioanruf an. Call-Attribute können Rufnummern enthalten und sollten nicht in öffentliche Protokolle kopiert werden.

## Diagnose bei `403`

Version 0.1.1 protokolliert bei **INFO** nur Registrierungsdauer, lokalen Port, boolesche Eigenschaften der SIP-Kennung und Kontaktadresse, SIP-Statuscodes sowie Digest-Verfahren (`MD5`, `qop=auth`, bloße Anwesenheit von Realm/Nonce/Opaque). **Nicht** protokolliert werden Passwort, Authentifizierungsname, Digest-Antwort, Realm/Nonce-Wert, Kennung, vollständige SIP-Kopfzeilen, Rufnummern oder Pakete. Home Assistant → Geräte & Dienste → Speedport Anrufereignisse → Diagnose herunterladen liefert nur die erlaubten Felder und den Registrierungszustand. Ein `403` nach Digest stoppt weitere Registrierungsversuche, bis der Eintrag neu geladen wird; so wird das Konto nicht alle 30 Sekunden erneut abgewiesen.

Die Diagnose kann Unterschiede zur erfolgreichen Mac-Anmeldung eingrenzen, aber **sie kann das im HA-Formular gespeicherte Passwort nicht als korrekt beweisen**. Bei dauerhaftem `403` zuerst den in HA gespeicherten IP-Telefon-Zugang lokal neu prüfen; keine Zugangsdaten, SIP-Rohmitschnitte oder komplette HA-Konfigurationsdateien versenden. Für eine erneute Anmeldung nur den deaktivierten Eintrag gezielt aktivieren bzw. neu laden, wenn kein zweiter SIP-Client mit demselben Konto aktiv ist.

## Lokale Tests

`python3 tests/test_speedport.py` (mit Home-Assistant-Modulattrappen für SIP-Protokoll; ersetzt keinen HA-Start oder Speedport-Livetest).
