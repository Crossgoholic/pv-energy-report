# PV-Verbrauchs- & Amortisationsreport

Domänenbegriffe für die Erfassung, PV-Anteil-Zuordnung und wirtschaftliche Amortisationsauswertung von Stromverbrauchern in Home Assistant.

## Language

**Gesamtverbrauch**:
Der gesamte elektrische Energiebezug des Haushalts in kWh innerhalb eines Zeitintervalls, gemessen am zentralen Energiemanagementsystem.
_Avoid_: Totalverbrauch, Hausverbrauch

**PV-Verbrauch**:
Die elektrische Energiemenge in kWh, die durch direkte PV-Erzeugung sowie Batteriespeicher-Entladung gedeckt wird (der Speicher wird ausschließlich aus PV geladen).
_Avoid_: Solarverbrauch, PV-Stromverbrauch

**Netzbezug**:
Die elektrische Energiemenge in kWh, die aus dem öffentlichen Stromnetz bezogen wird.
_Avoid_: Stromzukauf, Netzstrom

**Netzeinspeisung**:
Die überschüssige PV-Energiemenge in kWh, die in das öffentliche Stromnetz abgegeben und vergütet wird.
_Avoid_: Einspeisung, Überschussabgabe

**Verbrauchskategorie**:
Eine benannte Gliederungsebene für den Stromverbrauch im Report: **Gesamtverbrauch**, **Wärmepumpe**, **Elektroauto**, **Andere Verbraucher** und **Übriger Haushalt**.
_Avoid_: Verbrauchergruppe, Gerätetyp

**Andere Verbraucher**:
Explizit konfigurierte und einzeln gemessene Sub-Verbraucher außerhalb von Wärmepumpe und Elektroauto, etwa Pool oder Klimaanlage.
_Avoid_: Sonstige Verbraucher, Restverbrauch

**Übriger Haushalt**:
Der nicht einzeln gemessene Restverbrauch, definiert als **Gesamtverbrauch** abzüglich **Wärmepumpe**, **Elektroauto** und **Andere Verbraucher**.
_Avoid_: Andere Verbraucher, Sonstiges, Grundlast

**PV-Deckungsgrad**:
Der Anteil des **PV-Verbrauchs** am **Gesamtverbrauch** des gesamten Haushalts in einem Zeitintervall, anhand dessen der PV-Anteil proportional auf einzelne **Verbrauchskategorien** umgelegt wird.
_Avoid_: Autarkiegrad

**Amortisation**:
Die vollständige Deckung der Netto-Investitionskosten einer PV- und Speicheranlage durch den kumulierten **Gesamtertrag**.
_Avoid_: Break-even, Rückfluss

**Gesamtertrag**:
Die Summe aus eingesparten Strombezugskosten (**PV-Verbrauch** multipliziert mit dem Bezugstarif der jeweiligen **Tarifperiode**) und erhaltener Einspeisevergütung.
_Avoid_: Ersparnis, Gewinn

**Tarifperiode**:
Ein datumsbezogener Gültigkeitszeitraum mit festem Strombezugspreis und Einspeisevergütungssatz je kWh.
_Avoid_: Preisstufe, Stromvertrag

**Backfill**:
Der nachträgliche Import historischer Verbrauchs-, Erzeugungs- oder Ladedaten für den Zeitraum zwischen Anlageninbetriebnahme und Beginn der laufenden Datenerfassung.
_Avoid_: Nachladen, Migration
