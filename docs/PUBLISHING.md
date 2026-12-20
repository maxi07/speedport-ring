# Veröffentlichung

## Aktuelle Vorgaben

Seit Home Assistant 2026.11 ist HACS als Marketplace integriert. Der Katalog bleibt `hacs/default`. Dieses Repository ist eine **Integration**, kein Dashboard-Plugin.

Offizielle Referenzen:

- [Marketplace-Veröffentlichung](https://contributors.home-assistant.io/marketplace/guides/integrations/)
- [hacs.json](https://contributors.home-assistant.io/marketplace/reference/hacs-json/)
- [Validierung](https://contributors.home-assistant.io/marketplace/reference/validation/)
- [Katalogaufnahme](https://contributors.home-assistant.io/marketplace/guides/catalog/)
- [HACS Publisher-Dokumentation](https://www.hacs.xyz/docs/publish/)

Die Integration liegt vollständig in `custom_components/speedport_ring`. Lokale Brand-Bilder sind in dessen `brand`-Ordner; `translations/en.json` und `de.json` sind vollständige Laufzeitübersetzungen. Der Sidecar ist ein separat betriebenes Docker-Programm: Der Marketplace installiert ihn nicht automatisch.

Die HACS-Action kann ausschließlich **öffentliche** Repositories validieren. Bei einem privaten Repository schlägt dieser Job deshalb fehl, auch wenn lokale Prüfung, hassfest und HA-Tests bestehen. Nicht mit `ignore` oder `continue-on-error` umgehen; vor dem Release nach der bewussten Sichtbarkeitsänderung erneut ausführen.

## Freigabecheckliste

1. Private Daten und Secrets im Repository **einschließlich Git-Historie** vor einer Sichtbarkeitsänderung prüfen. Keine Produktionskonfigurationen, Token, Rufnummern oder privaten TLS-Schlüssel veröffentlichen.
2. Repository öffentlich machen; Beschreibung, Themen und aktivierte Issues prüfen. Vorgeschlagene Themen: `home-assistant`, `hacs`, `marketplace`, `speedport`, `sip`, `docker`.
3. PR in den Default-Branch übernehmen. `Validate` muss ohne ignorierte Prüfungen erfolgreich sein: HACS, hassfest und HA-Testmatrix.
4. Die Mindestversion ist HA `2026.12.0`. Das Paket wurde zusätzlich gegen die aktuelle stabile Version `2026.12.3` geprüft. Der Hardware-/HTTPS-Test mit Speedport Smart 4 wurde vom Betreiber auf HA 2026.10.0 bestätigt; das ist keine Behauptung eines Hardwaretests mit jeder neueren HA-Version.
5. Auf dem Zielgerät den neuen Stand testen: echtes Klingeln, Annehmen/Auflegen, HA-Neustart, Sidecar-Neustart und Registrierungsverlängerung.
6. Einen vollständigen GitHub-Release erstellen, nicht nur einen Tag. Tag und Integrationsmanifest müssen dieselbe Version haben (`0.5.0`). Sidecar-Quellstand und lokale Image-Version ebenfalls synchron halten.

Nach Freigabe und grüner CI auf dem finalen Commit:

```sh
git tag 0.5.0
git push origin 0.5.0
gh release create 0.5.0 --verify-tag --draft \
  --title "Speedport Ring 0.5.0" \
  --notes "Home Assistant 2026.12.0+; automatic SIP credential management, local branding and English/German setup. Docker sidecar required; see README for installation and upgrades."
```

Den Entwurf prüfen und erst danach veröffentlichen. Der normale Repository-Inhalt genügt; `zip_release` ist nicht nötig. Die erzeugte Konfiguration liegt außerhalb des Integrationsordners, daher ist auch kein `persistent_directory` erforderlich.

## Katalogaufnahme

Das öffentliche Repository kann vor Aufnahme als benutzerdefiniertes Repository installiert werden. Für die Aufnahme in den Standardkatalog:

1. Als Repository-Eigentümer oder wesentlicher Mitwirkender `hacs/default` forken und einen neuen Branch von `master` erstellen.
2. `maxi07/speedport-ring` alphabetisch in die JSON-Liste `integration` aufnehmen.
3. Die PR-Vorlage vollständig ausfüllen: veröffentlichter Release sowie Links zu erfolgreichen HACS- und hassfest-Läufen ohne `ignore`.
4. Die Aufnahme nicht als erfolgt ankündigen, bevor der Katalog-PR tatsächlich übernommen wurde. Eine Prüfung kann Monate dauern.

Ein privates Repository, ein offener Entwicklungs-PR oder ein Release-Entwurf allein ist **keine** veröffentlichte Marketplace-Integration.

## Pflege

Die CI testet HA 2026.12.0 und die jeweils neueste stabile Version; sie läuft auch wöchentlich. Dependabot aktualisiert die gepinnten GitHub Actions. Brand-PNGs werden aus den eigenen SVGs in `assets/` erzeugt; Icon 256/512 Pixel, Logo 650×256/1300×512 Pixel, transparent und mit dunkler Logo-Variante.
