# Nodeblick – Bitcoin-Gebührendashboard

Schlanke eigene Weboberfläche für einen vorhandenen Bitcoin-Core-Knoten. Funktioniert mit Pruning. Benötigt weder txindex, Electrs, MariaDB, Docker noch SSH. Alle Blockchain-, Mempool- und Gebührenmesswerte stammen ausschließlich vom eigenen Bitcoin Core. Der optionale BTC/EUR-Kurs stammt von der öffentlichen Kraken-API (standardmäßig aktiv). Keine externen Schriftarten oder Tracking. Das Dashboard sendet keine Transaktionen und kennt keine Wallet-Befehle.

## 1. LXC vorbereiten

Empfohlen: unprivilegierter Debian- oder Ubuntu-LXC, 1 vCPU, 512 MB bis 1 GB RAM, 4–8 GB virtuelle Festplatte, feste private IPv4-Adresse. Die Bitcoin-VM und der LXC müssen einander über ihr privates Netz erreichen. Keine Weiterleitung für 8332 oder 8080 ins Internet einrichten.

Das Archiv in den LXC übertragen. Ein Beispiel für den Proxmox-Host, wenn die Datei bereits auf dem Host liegt (CTID ersetzen):

    pct push 105 /pfad/nodeblick-lxc.tar.gz /root/nodeblick-lxc.tar.gz

Anschließend im LXC als root:

    apt update
    apt install python3 -y
    cd /root
    tar -xzf nodeblick-lxc.tar.gz
    cd nodeblick
    bash install.sh 192.168.1.20 192.168.1.21

Die erste IP ist die deiner Bitcoin-VM, die zweite die des LXC. Unbedingt beide ersetzen. Das Skript richtet einen eigenen Systembenutzer und systemd-Dienst ein, erzeugt ein zufälliges RPC-Passwort und gibt die benötigten Bitcoin-Core-Konfigurationszeilen aus. Es ändert nichts auf der Bitcoin-VM.

## 2. Bitcoin-VM: eingeschränkten RPC-Zugang einrichten

Öffne als bisheriger Bitcoin-Benutzer:

    nano ~/snap/bitcoin-core/common/.bitcoin/bitcoin.conf

Übernimm die durch das Installationsskript erzeugten Zeilen in den allgemeinen/Mainnet-Abschnitt, nicht an einen etwaigen Testnet-Abschnitt. Die restliche Konfiguration bleibt erhalten. Doppelte widersprüchliche Einstellungen vermeiden. Die Zeilen sehen so aus (die IPs und den Hash NICHT aus diesem Beispiel übernehmen):

    server=1
    rpcbind=127.0.0.1
    rpcbind=192.168.1.20
    rpcallowip=192.168.1.21/32
    rpcauth=nodeblick:<salt>$<hash>
    rpcwhitelist=nodeblick:getblockchaininfo,getmempoolinfo,getnetworkinfo,getnettotals,estimatesmartfee
    rpcwhitelistdefault=0

Das Skript speichert die tatsächlichen Zeilen zusätzlich unter /root/nodeblick-bitcoin.conf.txt im LXC. Dieses Dokument enthält lediglich den gehashten RPC-Zugang, nicht das Klartextpasswort.

rpcwhitelistdefault=0 lässt die vorhandene lokale CLI-Cookie-Authentifizierung weiter funktionieren. Wenn du bereits eine restriktivere Whitelist-Konfiguration verwendest, übernimm diese Zeile nicht ungeprüft; erhalte deine bestehenden Zugriffsrechte. Bestehende rpcbind/rpcallowip-Einträge auf zu breite Freigaben überprüfen. Die Erstinstallation verwendet standardmäßig den separaten, gehashten rpcauth-Zugang. Bestehende, funktionierende RPC-Konfigurationen (auch rpcuser/rpcpassword) werden beim Update nicht geändert. Bei Klartextpasswörtern insbesondere das Kommentarzeichen # vermeiden und ein langes, eindeutiges Passwort verwenden.

**RPC nur in einem vertrauenswürdigen privaten Netz:** HTTP-Basic-Authentifizierung wird ohne TLS übertragen. Ein lokales Netz ist nicht automatisch sicher; die IP-Beschränkung plus ein separater Account mit wenigen lesenden Methoden reduziert die Angriffsfläche, ist aber keine vollständige Sicherheitsgrenze. Bitcoin Core RPC niemals aus dem Internet erreichbar machen.

Wenn UFW in der Bitcoin-VM bereits aktiv ist, ausschließlich den LXC freigeben:

    sudo ufw allow from 192.168.1.21 to any port 8332 proto tcp

IPs anpassen. Proxmox-Firewall entsprechend konfigurieren, sofern aktiviert. Nicht die ganze RPC-Schnittstelle pauschal freigeben. Falls UFW aus ist, nicht blind aktivieren (bestehende Regeln/Verwaltungszugang beachten); stattdessen eine passende Firewall-Regel auf VM/Hypervisor konfigurieren.

Bitcoin Core dann einmal sauber neu starten (der Stop kann dauern):

    sudo systemctl restart bitcoind

Kein reindex, kein Löschen alter Daten, kein Ändern von prune.

## 3. Dashboard nutzen

Im Browser auf deinem lokalen Netz:

    http://192.168.1.21:8080

IP ersetzen. Die Oberfläche ist absichtlich ohne Login, ausschließlich für ein vertrauenswürdiges LAN; über die LXC-/Proxmox-Firewall bei Bedarf auch Port 8080 auf dein Verwaltungsnetz beschränken. Kein Portforwarding.

Alle 15 Sekunden wird eine feste Anzahl von lesenden RPC-Methoden abgefragt. Schätzungen werden in sat/vB umgerechnet und sind keine Bestätigungsgarantie. Wenn die Node neu synchronisiert oder die Gebührenstatistik noch nicht ausreicht, fehlen einzelne Schätzungen. Der Verlauf wird erst ab Dashboard-Start gesammelt (RAM, ca. eine Stunde) und geht beim Neustart verloren. Bei einer Verbindungsstörung wird der letzte Messwert sichtbar als veraltet markiert. Der Browser erhält keine RPC-Zugangsdaten.

## 4. Bestehendes Dashboard aktualisieren

Neue Version des Archivs in den LXC laden und entpacken, dann im entpackten Ordner als root:

    bash update.sh

Das Skript sichert die bisherigen Anwendungsdateien unter /opt/nodeblick/.backup.* und ersetzt nur dashboard.py und index.html. Es startet ausschließlich Nodeblick neu, nicht Bitcoin Core. /etc/nodeblick.env, die systemd-Unit und bitcoin.conf bleiben unangetastet. Bei einem direkt erkannten Startfehler stellt es die vorherige App wieder her. Nicht erneut install.sh ausführen.

Der BTC/EUR-Kurs wird aus https://api.kraken.com/0/public/Ticker?pair=XBTEUR im LXC alle 60 Sekunden abgefragt (HTTPS, keine Anmeldung, keine Weitergabe von RPC- oder Transaktionsdaten). Der letzte Kurs bleibt bei einem Fehler als veraltet gekennzeichnet; nach einem Neustart wird der Kurs neu geladen. Die Node-Abfragen laufen unabhängig weiter. Ohne Internetzugang oder bei API-Ausfall bleibt die EUR-Anzeige leer bzw. veraltet. Der Börsenkurs ist indikativ, kein garantierter Ausführungskurs. Die Transaktionsgröße für die Beispielkosten ist im Dashboard frei einstellbar (anfangs 140 vB). Die Gebühr wird auf ganze Satoshis aufgerundet.

Optional: Für einen rein lokalen Betrieb PRICE_ENABLED=0 in /etc/nodeblick.env ergänzen und nur nodeblick neu starten. Für HTTPS muss der LXC über gültige CA-Zertifikate (Ubuntu/Debian: ca-certificates) verfügen.

## Verwaltung und Diagnose

Im LXC:

    systemctl status nodeblick
    journalctl -u nodeblick -n 50 --no-pager
    systemctl restart nodeblick

Bei 401: konfigurierten RPC-Benutzernamen und Passwort prüfen. Bei 403: rpcallowip, Firewall und rpcwhitelist prüfen. Bei Verbindungsfehler: IP, Route, Firewall, Bitcoin-Core-Dienst prüfen.

In der Bitcoin-VM:

    sudo ss -ltn | grep 8332
    bitcoin-core.cli getblockchaininfo

RPC darf lokal und an der internen VM-IP lauschen, nicht an 0.0.0.0 oder einer extern erreichbaren Schnittstelle.

## Deinstallation

Im LXC als root:

    systemctl disable --now nodeblick
    rm /etc/systemd/system/nodeblick.service
    systemctl daemon-reload
    rm -r /opt/nodeblick
    rm /etc/nodeblick.env /root/nodeblick-bitcoin.conf.txt

Auf der Bitcoin-VM die ausschließlich für Nodeblick eingetragenen rpcauth/rpcwhitelist/rpcallowip/rpcbind-Zeilen und Firewall-Regel wieder entfernen, ursprüngliche RPC-Konfiguration wiederherstellen und bitcoind sauber neu starten.

## Technische Quellen

- Bitcoin Core RPC-Dokumentation: https://bitcoincore.org/en/doc/32.0.0/rpc/util/estimatesmartfee/
- Öffentliche Kraken-Kurs-API: https://docs.kraken.com/api-reference/market-data/get-ticker-information
- Bitcoin Core RPC-Sicherheit: https://github.com/bitcoin/bitcoin/blob/master/doc/JSON-RPC-interface.md
