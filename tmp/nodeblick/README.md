# Nodeblick – Bitcoin-Gebührendashboard

Schlanke eigene Weboberfläche für einen vorhandenen Bitcoin-Core-Knoten. Funktioniert mit Pruning.
Benötigt weder txindex, Electrs, MariaDB, Docker noch SSH. Alle Blockchain-, Mempool- und
Gebührenmesswerte stammen ausschließlich vom eigenen Bitcoin Core. Der optionale BTC/EUR-Kurs stammt
von der öffentlichen Kraken-API (standardmäßig aktiv). Keine externen Schriftarten oder Tracking.
Das Dashboard sendet keine Transaktionen und kennt keine Wallet-Befehle.

## 1. LXC vorbereiten

Empfohlen: unprivilegierter Debian- oder Ubuntu-LXC, 1 vCPU, 512 MB bis 1 GB RAM, 4–8 GB virtuelle
Festplatte, feste private IPv4-Adresse. Die Bitcoin-VM und der LXC müssen einander über ihr privates
Netz erreichen. Keine Weiterleitung für 8332 oder 8080 ins Internet einrichten.

Das Archiv in den LXC übertragen. Ein Beispiel für den Proxmox-Host, wenn die Datei bereits auf dem
Host liegt (CTID ersetzen):

    pct push 105 /pfad/nodeblick-lxc.tar.gz /root/nodeblick-lxc.tar.gz

Anschließend im LXC als root:

    apt update
    apt install python3 -y
    cd /root
    tar -xzf nodeblick-lxc.tar.gz
    cd nodeblick
    bash install.sh 192.168.1.20 192.168.1.21

Die erste IP ist die deiner Bitcoin-VM, die zweite die des LXC. Unbedingt beide ersetzen. Das Skript
richtet einen eigenen Systembenutzer und systemd-Dienst ein, erzeugt ein zufälliges RPC-Passwort und
gibt die benötigten Bitcoin-Core-Konfigurationszeilen aus. Es ändert nichts auf der Bitcoin-VM.

## 2. Bitcoin-VM: eingeschränkten RPC-Zugang einrichten

Öffne als bisheriger Bitcoin-Benutzer:

    nano ~/snap/bitcoin-core/common/.bitcoin/bitcoin.conf

Übernimm die durch das Installationsskript erzeugten Zeilen in den allgemeinen/Mainnet-Abschnitt,
nicht an einen etwaigen Testnet-Abschnitt. Die restliche Konfiguration bleibt erhalten. Doppelte
widersprüchliche Einstellungen vermeiden. Die Zeilen sehen so aus (die IPs und den Hash NICHT aus
diesem Beispiel übernehmen):

    server=1
    rpcbind=127.0.0.1
    rpcbind=192.168.1.20
    rpcallowip=192.168.1.21/32
    rpcauth=nodeblick:<salt>$<hash>
    rpcwhitelist=nodeblick:getblockchaininfo,getmempoolinfo,getnetworkinfo,getnettotals,estimatesmartfee,getpeerinfo,getrawmempool
    rpcwhitelistdefault=0

Das Skript speichert die tatsächlichen Zeilen zusätzlich unter /root/nodeblick-bitcoin.conf.txt im
LXC. Dieses Dokument enthält lediglich den gehashten RPC-Zugang, nicht das Klartextpasswort.

rpcwhitelistdefault=0 lässt die vorhandene lokale CLI-Cookie-Authentifizierung weiter funktionieren.
Wenn du bereits eine restriktivere Whitelist-Konfiguration verwendest, übernimm diese Zeile nicht
ungeprüft; erhalte deine bestehenden Zugriffsrechte. Bestehende rpcbind/rpcallowip-Einträge auf zu
breite Freigaben überprüfen. Die Erstinstallation verwendet standardmäßig den separaten, gehashten
rpcauth-Zugang. Bestehende, funktionierende RPC-Konfigurationen (auch rpcuser/rpcpassword) werden
beim Update nicht geändert. Bei Klartextpasswörtern insbesondere das Kommentarzeichen # vermeiden
und ein langes, eindeutiges Passwort verwenden.

**RPC nur in einem vertrauenswürdigen privaten Netz:** HTTP-Basic-Authentifizierung wird ohne TLS
übertragen. Ein lokales Netz ist nicht automatisch sicher; die IP-Beschränkung plus ein separater
Account mit wenigen lesenden Methoden reduziert die Angriffsfläche, ist aber keine vollständige
Sicherheitsgrenze. Bitcoin Core RPC niemals aus dem Internet erreichbar machen.

Wenn UFW in der Bitcoin-VM bereits aktiv ist, ausschließlich den LXC freigeben:

    sudo ufw allow from 192.168.1.21 to any port 8332 proto tcp

IPs anpassen. Proxmox-Firewall entsprechend konfigurieren, sofern aktiviert. Nicht die ganze
RPC-Schnittstelle pauschal freigeben. Falls UFW aus ist, nicht blind aktivieren (bestehende
Regeln/Verwaltungszugang beachten); stattdessen eine passende Firewall-Regel auf VM/Hypervisor
konfigurieren.

Bitcoin Core dann einmal sauber neu starten (der Stop kann dauern):

    sudo systemctl restart bitcoind

Kein reindex, kein Löschen alter Daten, kein Ändern von prune.

## 3. Dashboard nutzen

Im Browser auf deinem lokalen Netz:

    http://192.168.1.21:8080

IP ersetzen. Die Oberfläche ist absichtlich ohne Login, ausschließlich für ein vertrauenswürdiges
LAN; über die LXC-/Proxmox-Firewall bei Bedarf auch Port 8080 auf dein Verwaltungsnetz beschränken.
Kein Portforwarding.

### Sicherheitsgrenzen

Nodeblick verwendet den kleinen HTTP-Server der Python-Standardbibliothek und ist **kein
öffentlicher Webdienst**. Keine Anmeldung und kein TLS werden für die lokale Oberfläche
nachgerüstet; Zugriff durch andere Geräte im freigegebenen LAN bleibt möglich.

- Der HTTP-Host muss der lokalen Ziel-IP, dem konfigurierten BIND_HOST oder dem LXC-Hostnamen
  entsprechen. Zusätzliche private DNS-Aliase sind optional in /etc/nodeblick.env als
  `WEB_ALLOWED_HOSTS=nodeblick.home.arpa,weiterer-alias.example` (ohne Port, keine Wildcards)
  zulässig. Direktzugriff per IP funktioniert unverändert. Damit werden fremde DNS-Namen
  abgewiesen, auch wenn sie auf die lokale IP umgebogen werden. Fremde Browser-Ursprünge
  dürfen die API nicht per Fetch-Metadaten ansprechen; es gibt keine CORS-Freigabe.
- Das ausgelieferte JavaScript wird per SHA-256-Hash in der Content-Security-Policy erlaubt.
  Fremde Inline-Skripte, Inline-Ereignisattribute und externe Skripte sind nicht freigegeben.
  Inline-CSS bleibt für die bestehende Oberfläche erforderlich. Peer- und RPC-Text wird
  mittels textContent angezeigt; generiertes SVG verwendet Zahlen und feste Labels.
- Maximal 16 HTTP-Verbindungen werden gleichzeitig bearbeitet, davon maximal acht
  Historienabfragen und zwei gebündelte Netzwerkhistorien. Inaktive Sockets haben ein
  10-Sekunden-Timeout. Überlast wird mit HTTP 503 beantwortet, statt beliebig weitere
  Threads zu starten. Das begrenzt Ressourcenverbrauch, verhindert aber nicht jeden DoS.
- RPC-/Kursantworten sind größenbegrenzt; nicht standardkonformes JSON, doppelte Felder
  in Antwortumschlägen bzw. einzelnen JSON-Einträgen und ungültige RPC-Antwort-IDs werden
  abgewiesen. Fehlerhafte Messwerte werden nicht
  als gültige Zahlen gespeichert. Bei ausbleibenden Hauptmessungen zeigt der Status
  nach spätestens 45 Sekunden veraltete Daten an.
- Historien-Leseverbindungen öffnen SQLite im Nur-Lese-Modus. Große Abfragen lesen
  in kurzen Batches, damit laufende Messungen nicht unnötig lange blockiert werden.
  Das bestehende Datenbanklimit, alle Zeiträume und die tatsächlichen Messwerte bleiben
  erhalten.

Die Python-, SQLite-, OpenSSL- und Bitcoin-Core-Systempakete müssen weiterhin durch
reguläre Sicherheitsupdates gepflegt werden. Eine öffentliche Bereitstellung benötigt
ein separat abgestimmtes Konzept für Authentifizierung, TLS und Ressourcenlimits.

Alle 15 Sekunden wird eine feste Anzahl von lesenden RPC-Methoden abgefragt. Schätzungen werden in
sat/vB umgerechnet und sind keine Bestätigungsgarantie. Wenn die Node neu synchronisiert oder die
Gebührenstatistik noch nicht ausreicht, fehlen einzelne Schätzungen. Orange kennzeichnet
ausschließlich Messwerte seit dem Öffnen der aktuellen Browserseite, auch wenn sie bereits in SQLite
liegen. Ältere Werte sind violett; die Farbe ändert nichts an der Speicherung. Bei einer
Verbindungsstörung wird der letzte Messwert sichtbar als veraltet markiert. Der Browser holt aktuelle
Daten nur alle 30 Sekunden ab; der RAM-Puffer liefert dabei alle vollständigen 15-Sekunden-Messpunkte
für die Diagramme. Der Browser erhält keine RPC-Zugangsdaten.

## 4. Bestehendes Dashboard aktualisieren

Neue Version des Archivs in den LXC laden und entpacken, dann im entpackten Ordner als root:

    bash update.sh

Das Skript sichert die bisherigen Anwendungsdateien unter /opt/nodeblick/.backup.* und ersetzt nur
dashboard.py, historydb.py, extra.py und index.html. Es legt das Datenverzeichnis /var/lib/nodeblick
mit dem Eigentümer nodeblick an bzw. verwendet es weiter; die Datenbank wird nicht gelöscht. Es
startet ausschließlich Nodeblick neu, nicht Bitcoin Core. /etc/nodeblick.env, die systemd-Unit und
bitcoin.conf bleiben unangetastet. Bei einem direkt erkannten Startfehler stellt es die vorherige
App wieder her. Gleichzeitige Updates werden durch eine Sperrdatei verhindert.
Auch bei einem abfangbaren Signal (INT/TERM/HUP) während des Dateiaustauschs versucht das
Skript, die vorherigen Dateien wiederherzustellen. Ein Stromausfall oder SIGKILL ist nicht
abfangbar; hierfür bleibt die Sicherung unter /opt/nodeblick/.backup.* erhalten.
Nicht erneut install.sh ausführen.

Regressionstests sind im GitHub-Quellbaum neben nodeblick/ unter nodeblick-tests/
abgelegt (nicht im Installationsarchiv). In diesem gemeinsamen Elternverzeichnis ausführen:

    for test in nodeblick-tests/test_*.py; do python3 "$test" || break; done
    node nodeblick-tests/test_ui.cjs

Der JavaScript-Test benötigt Node.js nur auf dem Testsystem; die eigentliche App weiterhin
nicht. Die Tests verwenden ausschließlich temporäre Dateien, synthetische RPC-Antworten
und lokale Loopback-Verbindungen. Die simulierten Updater-Tests verändern keine echten
Systempfade oder systemd-Dienste.

Der BTC/EUR-Kurs wird aus https://api.kraken.com/0/public/Ticker?pair=XBTEUR im LXC alle 60 Sekunden
abgefragt (HTTPS, keine Anmeldung, keine Weitergabe von RPC- oder Transaktionsdaten). Der letzte
Kurs bleibt bei einem Fehler als veraltet gekennzeichnet; nach einem Neustart wird der Kurs neu
geladen. Die Node-Abfragen laufen unabhängig weiter. Ohne Internetzugang oder bei API-Ausfall bleibt
die EUR-Anzeige leer bzw. veraltet. Der Börsenkurs ist indikativ, kein garantierter Ausführungskurs.
Die angezeigten ungefähren Gesamtkosten verwenden die mittlere BIP141-vSize der letzten bis zu 100
noch im lokalen Mempool befindlichen Transaktionen, anhand ihres lokalen Eintrittszeitpunkts (auf
ganze vB gerundet). Ohne aktuelle Detailabfrage wird der Mittelwert des gesamten Mempools verwendet
und entsprechend gekennzeichnet. Die Gebühr wird auf ganze Satoshis aufgerundet.

Optional: Für einen rein lokalen Betrieb PRICE_ENABLED=0 in /etc/nodeblick.env ergänzen und nur
nodeblick neu starten. Für HTTPS muss der LXC über gültige CA-Zertifikate (Ubuntu/Debian:
ca-certificates) verfügen.

## 5. Erweiterte Statistiken und Historie

Die bisherige Node-/RPC-Konfiguration bleibt grundsätzlich gültig. Für Peer-Details und
Gebührenverteilung muss in der **bereits vorhandenen** rpcwhitelist-Zeile für nodeblick lediglich
getpeerinfo und getrawmempool am Ende angehängt werden (keine zweite Zeile für denselben Benutzer
hinzufügen, da Whitelists zusammen geschnitten werden). Beispiel der vollständigen bisherigen Liste
mit Ergänzung:

    rpcwhitelist=nodeblick:getblockchaininfo,getmempoolinfo,getnetworkinfo,getnettotals,estimatesmartfee,getpeerinfo,getrawmempool

Andere Optionen, z. B. rpcuser/rpcpassword, rpcauth, rpcbind, rpcallowip und prune, unangetastet
lassen. Bitcoin Core einmal neu starten. Die erweiterten Abfragen laufen getrennt, sodass fehlende
Rechte die ursprünglichen Kennzahlen nicht beeinträchtigen.

- Die aktuelle Download-/Upload-Rate wird aus getnettotals-Differenzen berechnet; bei Neustart,
  Zählerrücksetzung oder langer Messlücke gibt es zunächst keinen Rate-Wert.
- Peer-Details werden alle 15 Sekunden gelesen (Ping, Verbindungsdauer, Version, Transport,
  gesendete/empfangene Bytes). Der einklappbare Abschnitt „Relay & Peer-Funktionen“ zeigt zusätzlich
  Dienste (servicesnames), Verbindungstyp, TX-Weiterleitung zu diesem Peer (relaytxes), letzten
  gemeinsamen Block (synced_blocks), letzte empfangene gültige Transaktion und letzten empfangenen
  Block sowie den BIP133-Gebührenfilter (minfeefilter in BTC/kvB, umgerechnet in sat/vB).
  Dienstnamen sind gemeldete Fähigkeiten, keine unabhängig bestätigte Softwareidentifikation. Keine
  Peer-IP-Adressen werden angezeigt oder gespeichert. Die Verbindungstypen sind aus Sicht der
  eigenen Node; eine Node kann gleichzeitig eingehende, Full-Relay- und Block-Relay-Verbindungen
  haben. Im Netzwerkbereich werden zusätzlich die von der eigenen Node gemeldeten Dienstbits, die
  P2P-Protokollversion und der lokale TX-Relay-Status aus getnetworkinfo gezeigt.
- Die Peer-Gebührenfilter werden gegen das eigene Relay-Minimum verglichen. Ein positiver Filter ≤
  dem eigenen Minimum signalisiert, dass TX-Ankündigungen in diesem Gebührenbereich nicht durch
  diesen Filter ausgeschlossen werden; er ist keine Annahmegarantie. Null bedeutet keinen positiven
  angekündigten Filter, fehlende Werte bleiben unbekannt. Peers ohne TX-Relay (einschließlich
  block-relay-only) werden separat ausgewiesen. Die Median-Rate positiver Filter und die
  aggregierten Kategorien werden ebenfalls in der SQLite-Historie gespeichert, jeweils bezogen auf
  das eigene Relay-Minimum zum Messzeitpunkt. Die neuen Spalten werden automatisch und ohne Verlust
  vorhandener Historie ergänzt.
- Die Gebührenverteilung wird alle 30 Sekunden über getrawmempool true ermittelt. Es werden
  Basisgebühren je BIP141-vB verwendet, nicht die paketübergreifende Mining-Priorisierung.
  Es gibt keine feste Grenze für die Anzahl der Transaktionen. Zum Schutz vor übergroßen
  RPC-Antworten bleibt die Grenze von 160 MiB pro Antwort bestehen. Bei Überschreitung wird
  die vorherige Auswertung als veraltet angezeigt.
  Die JSON-Antwort wird schrittweise verarbeitet; Transaktions-IDs werden weder gespeichert noch im
  Browser angezeigt. Bei erlaubter Abfrage bleibt das Dashboard auch bei Pruning funktionsfähig.
- SQLite speichert bei jeder erfolgreichen 15-Sekunden-RPC-Abfrage denselben Messpunkt
  wie der RAM-Puffer unter /var/lib/nodeblick/history.sqlite3 (bis zu 5.760 Messpunkte pro Tag).
  Kraken wird alle 60 Sekunden und die Gebührenverteilung alle 30 Sekunden abgefragt.
  Die Peer-Details werden zusätzlich unabhängig alle 15 Sekunden gemessen.
  Ihre zuletzt verfügbaren, nicht veralteten Werte können daher in mehreren aufeinanderfolgenden
  Messpunkten gleich sein. Die bestehende Historie bleibt unverändert erhalten
  (keine rückwirkend erfundenen Daten). Kein Speichern einzelner Transaktionen, Peer-Adressen oder
  RPC-Geheimnisse. Die Datenbankdatei ist auf 900 MiB beschränkt, mit Reserve für kurze
  Rollback-Journale. Ältere Werte (über 365 Tage) werden automatisch in begrenzten Stapeln entfernt;
  bei Platzknappheit werden die ältesten Messpunkte zur Wiederverwendung des Speicherplatzes
  gelöscht. Die Datei schrumpft dabei nicht unbedingt. Bei Datenbankfehlern bleiben Live-Daten
  verfügbar.
- Zeitraum im Diagramm: 1 Stunde, 24 Stunden, 7 Tage, 30 Tage oder 1 Jahr. Standardmäßig werden
  unveränderte gespeicherte Messwerte angezeigt. Historische Daten vor dem Seitenaufruf sind
  violett, neue Messwerte orange; Messlücken werden nicht künstlich aufgefüllt. Der globale
  Glättungsregler ermöglicht optional Mittelwerte je 1, 2, 5, 15 oder 60 Minuten, ohne die
  SQLite-Rohdaten zu verändern. Bei mehr als 25.000 Messwerten werden für weite Ansichten echte
  erste/letzte sowie minimale/maximale Werte je Zeitfenster gewählt, keine Durchschnittswerte (außer
  bei ausdrücklich gewählter Glättung). Über den frei wählbaren Zeitraum im Reiter Verlauf lassen
  sich einzelne Originalmesspunkte anzeigen. Frühere 30- und 60-Sekunden-Messwerte bleiben unverändert
  erhalten. Solange der gewählte Zeitraum noch nicht mit Messwerten gefüllt ist, zoomt die Zeitachse
  automatisch auf die tatsächlich vorhandenen Daten (ein einzelner Messpunkt bleibt sichtbar).
  Peer-Daten werden historisch nur aggregiert (Anzahl, Median-Ping, mittlere Verbindungsdauer,
  Gebührenfilter-Kategorien und Median positiver Filter), keine Einzel-Peer-Historie.

## Verwaltung und Diagnose

Im LXC:

    systemctl status nodeblick
    journalctl -u nodeblick -n 50 --no-pager
    systemctl restart nodeblick

Bei 401: konfigurierten RPC-Benutzernamen und Passwort prüfen. Bei 403: rpcallowip, Firewall und
rpcwhitelist prüfen. Bei Verbindungsfehler: IP, Route, Firewall, Bitcoin-Core-Dienst prüfen.

In der Bitcoin-VM:

    sudo ss -ltn | grep 8332
    bitcoin-core.cli getblockchaininfo

RPC darf lokal und an der internen VM-IP lauschen, nicht an 0.0.0.0 oder einer extern erreichbaren
Schnittstelle.

## Deinstallation

Im LXC als root:

    systemctl disable --now nodeblick
    rm /etc/systemd/system/nodeblick.service
    systemctl daemon-reload
    rm -r /opt/nodeblick

Optional nur wenn du auch die gesamte Messhistorie unwiederbringlich löschen willst:

    rm -r /var/lib/nodeblick

Für die Zugangsdaten (bei endgültiger Deinstallation):

    rm /etc/nodeblick.env /root/nodeblick-bitcoin.conf.txt

Auf der Bitcoin-VM die ausschließlich für Nodeblick eingetragenen
rpcauth/rpcwhitelist/rpcallowip/rpcbind-Zeilen und Firewall-Regel wieder entfernen, ursprüngliche
RPC-Konfiguration wiederherstellen und bitcoind sauber neu starten.

## Technische Quellen

- Bitcoin Core RPC-Dokumentation: https://bitcoincore.org/en/doc/32.0.0/rpc/util/estimatesmartfee/
- Öffentliche Kraken-Kurs-API:
  https://docs.kraken.com/api-reference/market-data/get-ticker-information
- BIP133 Peer-Gebührenfilter: https://bips.dev/133/
- Bitcoin Core Peer-Statistiken: https://bitcoincore.org/en/doc/32.0.0/rpc/network/getpeerinfo/
- Bitcoin Core Mempool-Details: https://bitcoincore.org/en/doc/32.0.0/rpc/blockchain/getrawmempool/
- Bitcoin Core RPC-Sicherheit:
  https://github.com/bitcoin/bitcoin/blob/master/doc/JSON-RPC-interface.md

## Reiter und Ressourcenanalyse

Nodeblick trennt Gebühren, Mempool, Peers, Netzwerk, Blockchain,
Ressourcen und den allgemeinen Verlauf. Jeder Fachbereich bietet
eigene fest zugeordnete Diagramme und auswählbare Zeiträume; die freie Messgrößen-Auswahl befindet
sich nur im Reiter Verlauf. Messwerte seit dem aktuellen Seitenaufruf sind orange, vorherige
violett. Die Glättung ist für alle Zeitreihen gemeinsam einstellbar und standardmäßig deaktiviert.
Fehlende Messzeiten werden
nicht interpoliert. Die Peer-Softwaregrafik zeigt die zwölf häufigsten
Versionsstrings und fasst weitere zusammen.

Unter **Ressourcen** lassen sich Download, Upload und eine selbst
gewählte Peer-Referenz vergleichen (Voreinstellung 1000/100 Mbit/s,
200 Peers). Diese Eingaben werden im Browser gespeichert und ändern
weder Bitcoin Core noch seine Konfiguration; die tatsächliche
maxconnections-Einstellung wird nicht ausgelesen. P95 und Maximalwert
beziehen sich auf gespeicherte Ratenmessungen, nicht auf exakte
Netzwerkspitzen. Rollierende 24-Stunden-Volumina werden aus Zähler-
differenzen abgeleitet; Rücksprünge und Lücken über 180 Sekunden werden
ausgelassen. Die Abdeckung wird angezeigt. Upload-Ziel und Status
stammen aus getnettotals; es handelt sich nicht um ein hartes
Bandbreitenlimit.

Die P2P-Nachrichtentypen aus getpeerinfo werden alle 15 Sekunden
verglichen. Nur unverändert beobachtete Peer-Verbindungen mit
monoton steigenden Zählern werden berücksichtigt; kurzlebige Peers
und Protokoll-Overhead können fehlen. Die Statistik ist deshalb eine
Teilmenge des gesamten Node-Traffics. Kategorien werden als Aggregate
in derselben SQLite-Datenbank gespeichert, ohne IPs oder individuelle
Peer-IDs. Historische Nachrichtentypen beginnen mit Installation dieses
Updates; frühere Werte können nicht nachträglich rekonstruiert werden.
Die vorhandene Historie bleibt erhalten. Das Gesamtlimit von 900 MiB
und die Aufbewahrung von 365 Tagen gelten weiterhin.

Das Update erfordert keine weiteren RPC-Methoden und keine Änderungen
an bitcoin.conf, /etc/nodeblick.env oder der bestehenden Service-Unit.

## Netzwerkvergleich: IPv4, IPv6, Tor und I2P

In den Reitern „Peers“ und „Netzwerk“ werden die vier Netztypen nebeneinander ausgewertet:
Anzahl der Peers, eingehende und ausgehende Verbindungen, Median der vorhandenen
Ping-Messungen sowie Download und Upload. Der Median reagiert weniger stark
auf einzelne langsame Peers. Der bisherige arithmetische Mittelwert bleibt
als separate Messreihe unter „Verlauf“ erhalten. Neue Median-Spalten werden
automatisch angelegt; alte Messwerte werden nicht umgedeutet. Die Median-Historie
beginnt mit dem Update.

Alle Zahlen werden in deutscher Schreibweise angezeigt. Latenzwerte unter einer
Sekunde erscheinen gerundet in ms, ab einer Sekunde mit höchstens zwei
Nachkommastellen in s. Zeitverlaufsachsen behalten die angegebene Einheit.
Kleine Netzwerkraten werden in kbit/s dargestellt; übliche Werte haben höchstens
zwei Nachkommastellen. Gebühren, BTC-Beträge und sehr feine Diagrammskalen
behalten bei Bedarf zusätzliche Präzision. In SQLite und der API bleiben
die numerischen Originalwerte unverändert.
Die Anzeige „Nutzbar“ beruht auf den Feldern reachable und limited von
getnetworkinfo; sie beweist keine externe Erreichbarkeit.

Die vorhandene getpeerinfo-Abfrage läuft jetzt alle 15 statt 60 Sekunden.
Es gibt keine neuen RPC-Methoden, die Gebührenverteilung bleibt bei
30 Sekunden und der Browser aktualisiert sich weiterhin alle 30 Sekunden.
Die Rateschätzung verwendet ausschließlich Differenzen der kumulierten
Peer-Bytezähler derselben Verbindung. Neue, verschwundene oder zurückgesetzte
Verbindungen können zu unvollständiger Erfassung führen. In der aktuellen
Tabelle ist die Rate dann mit ≥ gekennzeichnet und die Anzahl vergleichbarer
Peers sichtbar. Ohne vergleichbare Zähler bleibt die Rate unbekannt;
bei zwei aufeinanderfolgenden leeren Peer-Gruppen ist sie null.
Tor-/I2P-Overhead außerhalb der Bitcoin-P2P-Bytezähler ist nicht enthalten.
Andere Netztypen, beispielsweise CJDNS, zählen nicht zu den vier Reihen.

Die separate SQLite-Tabelle network_samples enthält ausschließlich
aggregierte Messwerte mit dem tatsächlichen Zeitpunkt der Peer-Abfrage.
Die bisherigen Tabellen werden nicht neu aufgebaut; die neue Historie
beginnt mit dem Update. Gesamtlimit (900 MiB) und Aufbewahrung (365 Tage)
gelten gemeinsam für alle Tabellen. Keinerlei Peer-Adressen werden gespeichert.

Vier Vergleichsdiagramme im Peers-Reiter zeigen Anzahl, eingehende und
ausgehende Peers sowie Median-Latenz je Netztyp. Die zwei Vergleichsdiagramme
im Netzwerk-Reiter zeigen Download und Upload je Netztyp. Die aktuelle
Vergleichstabelle bleibt im Netzwerk-Reiter als gemeinsame Übersicht.
Alle sechs Diagramme verwenden dieselben festen Netzwerkfarben
(IPv4 blau, IPv6 grün, Tor violett und I2P amber). Historische Linien sind
gestrichelt, seit dem Seitenaufruf erhaltene Werte durchgezogen. Zeitraum
und Glättung verwenden die vorhandenen globalen Einstellungen. Im Reiter
„Verlauf“ sind auch alle einzelnen Netzwerkreihen auswählbar. Bei weiten
Zeiträumen bleiben echte Extremwerte in der Übersicht erhalten. Der Browser
verwendet den letzten Stundenpuffer für laufende Aktualisierungen und fragt
die vollständige Vergleichshistorie gebündelt seltener ab (roh alle fünf
Minuten, geglättet jede Minute; nur im geöffneten Peers- oder Netzwerk-Reiter).


## Blockabstände und Prognose

Der Blockchain-Reiter hebt drei Werte hervor: den letzten vollständig
beobachteten Blockabstand und die Modell-Zeitpunkte für 50 % und 90 %
Wahrscheinlichkeit eines neuen Blocks ab jetzt. Beide Zeitpunkte basieren
auf demselben Bezugszeitpunkt und werden auf volle Minuten aufgerundet.
Mittlere Wartezeit, beobachtete Rate und Wahrscheinlichkeit innerhalb von
60 Minuten bleiben als Zusatzinformation sichtbar.

Die Blockanalyse verwendet die bereits vorhandenen SQLite-Messwerte
(15-Sekunden-Abtastung, ältere Daten 30 oder 60 Sekunden). Es werden keine
neuen RPC-Methoden oder Datenbank-Spalten benötigt. Blockabstände beziehen
sich auf die erste Beobachtung der neuen Blockhöhe durch Nodeblick, nicht
auf den exakten Mining-Zeitpunkt. Bei mehreren Blöcken zwischen zwei
Messungen, Synchronisierung, erkannten Reorganisationen oder größeren
Messlücken werden keine fiktiven Zwischenintervalle erzeugt. Die bereits
vorhandenen Felder für Synchronisierung und Headerzeit werden verwendet;
ältere Messungen werden konservativ anhand von Fortschritt und Blockalter
beurteilt.

**Modell:** Die beobachtete Blockrate λ = N / T ist der
Maximum-Likelihood-Schätzer einer konstanten Poisson-Rate: N sind die
Höhenfortschritte, T ist die gültige synchronisierte Messzeit in Sekunden.
Auch beobachtete Wartezeiten ohne Block sowie mehrere Höhenfortschritte
zwischen zwei aufeinanderfolgenden gültigen Messungen zählen. Größere
Lücken werden weder als Zeit noch als Fortschritt eingerechnet.
Für t Sekunden ab jetzt gilt:

- P(T_Wartezeit ≤ t) = 1 − exp(−λt)
- mittlere Wartezeit: 1 / λ
- 50-%-Zeitpunkt: ln(2) / λ
- 90-%-Zeitpunkt: ln(10) / λ

Die grüne Kurve ist die kumulative Modellwahrscheinlichkeit. Das
halbtransparente Band verwendet ein ungefähres 95-%-Intervall für die
Rate, λ × exp(±1,96 / √N), aus dem Zählfehler im Poisson-Modell. Es ist
kein garantierter Vorhersagebereich und berücksichtigt keine zukünftigen
Hashrate- oder Schwierigkeitsänderungen. Die Exponentialverteilung ist
gedächtnislos; seit dem letzten Block verstrichene Zeit wird nicht von
den Quantilen abgezogen. Erst ab zehn Höhenfortschritten, einer Stunde
gültiger Messzeit und einer aktuellen synchronisierten Messung (höchstens
180 Sekunden alt) wird eine Live-Prognose angezeigt.

**Datengrundlage:** Die violette Kurve ist die empirische kumulative
Verteilung der vollständig beobachteten Blockabstände. Bei t Minuten
zeigt sie den Anteil der Abstände ≤ t an. Auch Abstände über 60 Minuten
bleiben im Nenner. Sie ist eine beschreibende Referenz aus demselben Messfenster, kein unabhängiger
Modelltest und keine separate Prognose der Restwartezeit. Durch Messauflösung, fehlende kurze Abstände
bei Mehrfachfortschritten und Randverluste bei langen Abständen kann die
empirische Kurve verzerrt sein. Die Kurve bleibt bei einem Ausfall
historisch lesbar, Modellkurve und Prognosezeitpunkte werden ausgeblendet.

Der eigene Zeitraum (24 Stunden, 7 oder 30 Tage) gilt für beide Kurven.
Die 24-Stunden-Schätzung reagiert schneller auf Änderungen, schwankt
jedoch stärker; längere Zeiträume mischen ggf. unterschiedliche
Mining-Raten. Die globale Glättung beeinflusst ausschließlich den
separaten historischen Zeitplot, nicht die Modellparameter, Kennzahlen,
empirische Verteilung oder Rohdaten. Der zehnminütige Mainnet-Zielwert
dient nur der Orientierung.

## Quellcode-Übersicht

| Datei | Aufgabe |
| --- | --- |
| `dashboard.py` | RPC-Abfragen, Status, HTTP-Schnittstellen und Dienststart |
| `extra.py` | Peer-Details, Gebührenverteilung und P2P-Nachrichtenzähler |
| `historydb.py` | SQLite-Speicherung, Zeitreihen und Blockzeit-Modell |
| `index.html` | HTML, CSS und JavaScript der Weboberfläche |
| `install.sh` | Sichere Erstinstallation im privaten LXC |
| `update.sh` | App-Update mit Sicherung und Wiederherstellung |
| `nodeblick.service` | systemd-Dienst für den automatischen Start |

Die aktuelle Verzeichnis- und Installationsstruktur bleibt bewusst unverändert.
Das Projekt benötigt keine zusätzlichen Python-Pakete und keinen
JavaScript-Buildschritt. Die bestehende SQLite-Datei wird beim Update weder
ersetzt noch geleert.
