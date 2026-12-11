# PV Energy Report (Home Assistant Integration)

HACS-kompatible Home-Assistant-Custom-Integration zur Auswertung des Stromverbrauchs (Gesamtverbrauch vs. PV-Anteil) sowie zur **Amortisationsberechnung** der PV- und Speicheranlage.

## Features
- **Verbrauchskategorien**: Gesamtverbrauch, Wärmepumpe, Elektroauto, Andere Verbraucher (summiert & je Einzelgerät wie Pool oder Klimaanlage aufklappbar) sowie automatisch berechneter Übriger Haushalt.
- **Proportionale 15-Minuten-PV-Allokation**: Berechnet den PV-Anteil jeder Kategorie anhand des PV-Deckungsgrads (inkl. Batteriespeicher-Entladung = 100 % PV).
- **Portal- & Sensor-Support**:
  - **Fenecon FEMS**, **go-e (live)**, **Govee Home**, **Midea Smart Home**: Nutzung bestehender HA-Entitäten (`total_increasing`, `total`, `W`/`kW`).
  - **go-e Charging Session Export Portal**: Dedizierter CSV-Importer mit Session-ID-Deduplizierung.
  - **Bosch HomeCom (Wärmepumpe)**: Manuelle Eingabe / CSV-Import von App-Tages- oder Monatswerten sowie optionale HA-Entität.
- **Backfill & Schutzregeln**: Import aus HA-Langzeitstatistiken, Start-Salden, Messversatz-Schutz (`Übriger Haushalt >= 0`) und Ausfall-Glättung.
- **Sidebar-Report-Panel**: Zeitraumwahl (`Tag`, `Monat`, `Jahr`, `Seit Inbetriebnahme`, `Benutzerdefiniert`), SVG-Verbrauchsdiagramm, Amortisations-Prognose (12-Monats-Schnitt), CSV-Export und Tab *Verwaltung & Import*.

## Installation (HACS / Manuell)
1. Ordner `custom_components/pv_energy_report` in dein Home-Assistant-Verzeichnis `<config>/custom_components/pv_energy_report` kopieren (oder via HACS Custom Repository hinzufügen).
2. Home Assistant neu starten.
3. Unter **Einstellungen → Geräte & Dienste → Integration hinzufügen** nach **PV Energy Report** suchen und dem Setup-Assistenten folgen.
4. Anschließend erscheint **PV Report** in der Home-Assistant-Seitenleiste.

## Entwicklung & Tests
```bash
.venv/bin/pytest
```
