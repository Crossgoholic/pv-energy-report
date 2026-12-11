# Proportionale 15-Minuten-PV-Allokation je Verbrauchskategorie

Einzelverbraucher (Wärmepumpe, Elektroauto, Pool, Klimaanlage) messen nur ihren Gesamtbezug, während PV-, Speicher- und Netzflüsse nur am zentralen Fenecon-FEMS-Messpunkt bekannt sind. Die Integration berechnet deshalb den PV-Verbrauch je Verbrauchskategorie im 15-Minuten-Raster proportional zum jeweiligen PV-Deckungsgrad des Gesamthauses (wobei Speicherentladung zu 100 % als PV zählt, da der Speicher nie aus dem Netz geladen wird); grobe Backfill- oder App-Werte nutzen den PV-Deckungsgrad auf der feinsten gemeinsamen Zeitauflösung.

## Considered Options

- **Prioritäts-/Merit-Order-Zuordnung (z. B. Wallbox oder Wärmepumpe bevorzugt aus PV)**: Abgelehnt, da ohne Echtzeit-Schaltsignale physikalisch willkürlich und in der Amortisationsrechnung schwer nachvollziehbar.
- **Reine 1-Stunden-Intervalle (HA-Statistik-Standard)**: Abgelehnt für den Live-Betrieb, da wechselnde Bewölkung und taktende Lasten im 15-Minuten-Raster deutlich genauer abgebildet werden.

## Consequences

- Die Summe der PV-Anteile aller Verbrauchskategorien (inklusive `Übriger Haushalt`) entspricht bilanziell stets dem gesamten PV-Verbrauch des Hauses.
- Bei kurzzeitigem Messversatz zwischen Cloud-Sensoren und FEMS wird `Übriger Haushalt` auf `>= 0` geklemmt und die PV-Zuordnung proportional gedeckelt.
