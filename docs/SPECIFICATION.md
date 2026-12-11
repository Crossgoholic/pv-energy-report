# PV Energy Report (`pv_energy_report`) – Spezifikation & Architektur

Spezifikation für eine HACS-kompatible Home-Assistant-Custom-Integration zur Auswertung des Stromverbrauchs (Gesamtverbrauch vs. PV-Anteil) sowie zur **Amortisation** der PV- und Speicheranlage.

Verwandte Dokumente:
- Ursprungsanforderung: [anforderungen.txt](../anforderungen.txt)
- Fachbegriffe: [GLOSSARY.md](../GLOSSARY.md)
- Architekturentscheidungen:
  - [0001 – Hybrid-Anbindung über HA-Entitäten und gezielte Importe](./adr/0001-hybrid-ha-entities-and-imports.md)
  - [0002 – Proportionale 15-Minuten-PV-Allokation je Verbrauchskategorie](./adr/0002-proportional-pv-allocation.md)

---

## 1. Überblick & Systemgrenze

Die Integration **PV Energy Report** (`pv_energy_report`) kombiniert:
1. **Standard-HA-Entitäten** (Sensoren je **Verbrauchskategorie** und Amortisations-Kennziffern für Lovelace & Automatisierungen).
2. **Ein eigenes Home-Assistant-Sidebar-Report-Panel** mit interaktiver Verbrauchs- und Amortisationsauswertung, CSV-Export sowie einem eigenen **„Verwaltung & Import“**-Reiter.

Die Integration implementiert keine eigenen Live-Cloud-Scraper für alle externen Portale, sondern setzt primär auf **bereits in Home Assistant vorhandene Entitäten** und ergänzt diese um **gezielte CSV-/App-Importer** (vgl. [ADR 0001](./adr/0001-hybrid-ha-entities-and-imports.md)).

---

## 2. Portale, Verbrauchskategorien & Datenquellen

### 2.1 Verbrauchskategorien

| Verbrauchskategorie | Beschreibung | Primäre Quelle(n) | Darstellung im Report |
| :--- | :--- | :--- | :--- |
| **Gesamtverbrauch** | Gesamter elektrischer Haushaltsverbrauch | **Fenecon FEMS** (HA-Entität direkt oder Energiebilanz) | Gesamtzeile / Referenzbasis |
| **Wärmepumpe** | Stromverbrauch der Wärmepumpe | **Bosch HomeCom** (manuelle/CSV-Eingabe aus Handy-App; optional künftige HA-Entität, z. B. HACS *Bosch/Buderus Home Comfort* oder Zwischenzähler) | Summenzeile (mehrere Quellsensoren summierbar) |
| **Elektroauto** | Wallbox-Ladeverbrauch | **go-e** (laufend über HA-Entität; historisch via **go-e Charging Session Export Portal** CSV) | Summenzeile (mehrere Quellsensoren summierbar) |
| **Andere Verbraucher** | Explizit gemessene Einzelverbraucher (z. B. Pool, Klimaanlage) | **Govee Home** (HA-Entitäten), **Midea Smart Home** (HA-Entitäten), weitere **Home-Assistant**-Sensoren | Summenzeile + **aufklappbar je Einzelgerät** |
| **Übriger Haushalt** | Nicht einzeln gemessener Restverbrauch | Berechnet (`Gesamtverbrauch − gemessene Kategorien`, geklemmt auf `>= 0`) | Eigene Kategoriezeile |

### 2.2 Unterstützte HA-Sensortypen

Beim Mapping im Config Flow akzeptiert jede Quelle flexibel:
- Kumulative Energiezähler (`state_class: total_increasing`, `Wh`/`kWh`)
- Täglich/periodisch rücksetzende Energiezähler (`state_class: total`, `Wh`/`kWh`)
- Reine Leistungssensoren (`W`/`kW`), die automatisch per Riemann-Summe zu `kWh` integriert werden

### 2.3 Zentrale Bilanzgrößen (Fenecon FEMS)

Aus Fenecon FEMS werden benötigt:
- PV-Erzeugung (`kWh`)
- **Netzbezug** (`kWh`)
- **Netzeinspeisung** (`kWh`)
- Batteriespeicher-Ladung & -Entladung (`kWh`)
- **Gesamtverbrauch** (`kWh`): bevorzugte Nutzung eines direkten FEMS-Hausverbrauchssensors; falls nicht vorhanden, automatische Berechnung über die Energiebilanz:
  `Gesamtverbrauch = PV-Erzeugung + Netzbezug − Netzeinspeisung + Speicherentladung − Speicherladung`

Da der Fenecon-Speicher **nie aus dem Netz geladen wird**, gilt:
- **100 % der Batteriespeicher-Entladung zählt als PV-Verbrauch** (optional im Detailbericht unterteilt in *PV-Direkt* und *PV-Batterie*).
- Speicher-Wirkungsgradverluste werden nicht als Verbrauch gewertet, da die tatsächliche Entladung am Hausnetz maßgeblich ist.

---

## 3. Berechnungsmodell & Plausibilitätsregeln

### 3.1 Proportionale PV-Allokation (Live-Betrieb)

- Die laufende Erfassung erfolgt im **15-Minuten-Intervall**.
- In jedem Intervall gilt für den Haushalt:
  - `Haus_PV_Verbrauch = min(Gesamtverbrauch, max(0, Gesamtverbrauch − Netzbezug))` *(bzw. direkt `PV-Direktverbrauch + Speicherentladung`)*
  - `PV-Deckungsgrad = Haus_PV_Verbrauch / Gesamtverbrauch` (bei `Gesamtverbrauch > 0`, sonst `0`)
- Für jede gemessene **Verbrauchskategorie** (und jedes Einzelgerät unter **Andere Verbraucher**) wird der **PV-Verbrauch** proportional zugeordnet (vgl. [ADR 0002](./adr/0002-proportional-pv-allocation.md)):
  - `Kategorie_PV = Kategorie_Total × PV-Deckungsgrad`
  - `Kategorie_Netz = Kategorie_Total − Kategorie_PV`

### 3.2 Grobe Daten & Ladesessions

- **Grobe Summenwerte** (z. B. monatliche oder tägliche Bosch-HomeCom-App-Einträge, generische Tages-/Monats-CSVs): Berechnung von `PV-Verbrauch` über den **PV-Deckungsgrad** auf der **feinsten gemeinsamen Zeitauflösung** (Stunde, Tag oder Monat).
- **go-e-Ladesessions (CSV)**: Jede Session (`Start Time`, `Stop Time`, `kWh`) wird zeitlich gleichmäßig auf die zwischen Start- und Endzeit liegenden 15-Minuten-Intervalle aufgeteilt und dort jeweils mit dem konkreten 15-Minuten-**PV-Deckungsgrad** bewertet.

### 3.3 Schutzregeln gegen Messfehler

1. **Messversatz-Schutz**: Übersteigt die Summe der gemessenen Einzelverbraucher in einem Intervall kurzzeitig den **Gesamtverbrauch** (z. B. wegen unterschiedlicher Cloud-Abfragezeitpunkte von Govee/Midea vs. FEMS lokal), wird **Übriger Haushalt** auf `0 kWh` geklemmt und die PV-Anteile der Verbraucher werden proportional so skaliert, dass die Summe aller PV-Verbräuche den tatsächlichen `Haus_PV_Verbrauch` nicht überschreitet (mit Diagnosehinweis).
2. **Sensor-Ausfall-Glättung**: War ein kWh-Zähler länger als ein Intervall offline und liefert beim Reconnect einen großen Zählersprung, wird das erfasste Delta gleichmäßig/anteilig auf die verpassten Intervalle rückverteilt, statt komplett in das Reconnect-Intervall gebucht zu werden.

---

## 4. Backfill, CSV-Import & Deduplizierung

Zur lückenlosen Auswertung ab Anlagen-Inbetriebnahme stehen drei **Backfill**-Wege bereit:
1. **Home-Assistant-Langzeitstatistiken**: Automatisches Einlesen historischer Werte für bereits in HA laufende Entitäten (FEMS, go-e live, Govee, Midea).
2. **CSV- & App-Import**:
   - Dedizierter Importer für CSV-Exporte aus dem **go-e Charging Session Export Portal**
   - Generischer CSV-Import (Tages-/Monatswerte z. B. aus FEMS-Exporten oder Bosch)
   - Manuelle Eingabemaske für abgelesene **Bosch-HomeCom-App-Werte** (Tag/Monat)
3. **Start-Salden**: Konfigurierbare kumulierte Startwerte (`kWh` je Kategorie + bisheriger Ertrag in `€`) für Zeiträume vor jeglicher digitaler Aufzeichnung.

### Deduplizierung & Überschreibungsregeln
- **go-e-Sessions**: Automatische Deduplizierung anhand der eindeutigen `Session ID` aus dem go-e-CSV (mehrfache/überlappende Exporte erzeugen keine Doppelzählung).
- **Allgemeine CSV- & manuelle Importe**: Auswahl zwischen **„Nur Lücken füllen“** (Standard) und **„Vorhandene Werte dieses Verbrauchers im Zeitraum überschreiben“**.

---

## 5. Wirtschaftlichkeits- & Amortisationsmodell

Die **Amortisation** rechnet als klares Cashflow-Modell ohne Verzinsung, Inflation oder Steuern:

- **Gesamtertrag** je Intervall/Zeitraum:
  `Gesamtertrag = (Haus_PV_Verbrauch × Bezugstarif) + (Netzeinspeisung × Einspeisetarif)`
- **Tarifperioden**: Pflege beliebig vieler datumsbezogener Tarifzeiträume (`ab Datum`: `Bezugstarif €/kWh`, `Einspeisetarif €/kWh`), damit Preiswechsel historisch korrekt bleiben.
- **Investitionsbasis**: `Netto-Investitionskosten` (PV + Speicher abzüglich Förderung) sowie optionale `jährliche Betriebskosten` (Standard `0 €`).
- **Kennzahlen**:
  - Kumulierter **Gesamtertrag** (`€`, aufgeschlüsselt nach *eingesparten Bezugskosten* und *Einspeisevergütung*)
  - **Amortisationsgrad** (`%`) und **Restbetrag** (`€`)
  - **Prognostiziertes Amortisationsdatum**: Hochrechnung des verbleibenden Restbetrags auf Basis des gleitenden **12-Monats-Durchschnittsertrags** (bzw. des bisherigen Gesamtdurchschnitts, solange weniger als 12 Monate Daten vorliegen).

---

## 6. Benutzeroberfläche & Konfigurations-Workflow

### 6.1 HA Config Flow & Options Flow
Enthält ausschließlich das Grundsetup:
- Zuordnung der HA-Entitäten zu FEMS-Bilanzgrößen und **Verbrauchskategorien** (inkl. Benennung einzelner Geräte unter **Andere Verbraucher**)
- `Netto-Investitionskosten`, optionale `jährliche Betriebskosten`, `Inbetriebnahmedatum`

### 6.2 Sidebar-Report-Panel
1. **Report-Tab**:
   - Zeitraumwahl: `Tag`, `Monat`, `Jahr`, `Seit Inbetriebnahme`, `Benutzerdefiniert (Von–Bis)`
   - Verbrauchstabelle & gestapelte Diagramme je **Verbrauchskategorie** (`Total kWh`, `PV kWh`, `PV-Anteil %`, `Netz kWh`, `Einsparung €`), mit Aufklapp-Ansicht für die Einzelgeräte unter **Andere Verbraucher**
   - Amortisations-Bereich (Investition, Gesamtertrag, Fortschrittsbalken in %, Rest-€, prognostiziertes Amortisationsdatum)
   - **CSV-Export** der aktuell gefilterten Auswertung
2. **Verwaltung & Import-Tab**:
   - Pflege der **Tarifperioden**
   - Upload für **go-e-Session-CSVs** und generische Tages-/Monats-CSVs (inkl. Vorschau & Moduswahl *Lücken füllen* / *Überschreiben*)
   - Eingabemaske für manuelle **Bosch-HomeCom-App-Werte**
   - Auslösen des **HA-Langzeitstatistik-Backfills** sowie Pflege der **Start-Salden**
