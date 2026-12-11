# Hybrid-Anbindung über HA-Entitäten und gezielte Importe

Da Fenecon FEMS, go-e (live), Govee und Midea bereits als Home-Assistant-Entitäten vorliegen, während Bosch HomeCom aktuell nur per Handy-App zugänglich ist und historische go-e-Ladedaten aus dem Export-Portal stammen, bindet die Integration bestehende HA-Entitäten per Config Flow ein und ergänzt gezielte CSV-/Manuell-Importer statt eigener Cloud-Clients für alle Portale. Das vermeidet doppelte Cloud-Logins, Rate-Limits und fragile Scraper (insbesondere Bosch SingleKey-ID/2FA) und lässt dennoch zu, eine künftige Bosch-HA-Entität jederzeit nahtlos anzubinden.

## Considered Options

- **Eigene Cloud-API-Clients für alle fünf externen Portale**: Abgelehnt wegen hohem Wartungsaufwand, doppelter Abfragen zu bereits vorhandenen HA-Integrationen und instabiler App-Authentifizierung bei Bosch HomeCom.
- **Reine HA-Entitäten ohne Importer**: Abgelehnt, weil historische Ladesessions aus dem go-e Charging Session Export Portal und aktuelle Bosch-HomeCom-App-Werte dann nicht erfassbar wären.

## Consequences

- Für Bosch HomeCom stehen zunächst manuelle Eingabe/CSV-Import (mit Option auf spätere Verknüpfung einer HA-Entität) bereit.
- Das Datenmodell muss grobe App-/CSV-Historien und 15-Minuten-Live-Entitäten gemeinsam verarbeiten und sauber deduplizieren.
