# Bygg Sporfavn

Bygg en kjørbar førsteversjon av Sporfavn i dette repoet. Sporfavn skal gi GitHub Copilot i VS Code et lokalt minne på tvers av repoer på samme maskin. Lån idéene fra OpenClaws minnedel og skriv en selvstendig implementasjon. Den skal fungere uten OpenClaw, skytjenester eller API-nøkler.

## Lagring og søk

- Bruk Python, det offisielle MCP-SDK-et og standardbibliotekets SQLite-støtte. Kjør serveren lokalt over stdio.
- Lagre hvert minne som én lesbar Markdown-fil med stabil ID, tittel, innhold, omfang og valgfri kilde. Behold minnene til brukeren endrer eller sletter dem. Velg én fast datamappe utenfor koderepoene. La brukeren overstyre den med `SPORFAVN_HOME`.
- Bruk SQLite til fulltekstsøk. Indeksen skal kunne bygges opp igjen fra filene, også når brukeren har redigert eller slettet et notat for hånd.
- Et minne tilhører enten ett repo eller er felles for alle brukerens repoer. Lagre i aktivt repo som standard. Bruk felles omfang når brukeren ber om det. La Copilot sende en eksplisitt, stabil repo-ID, for eksempel `github.com/eier/repo`. Serveren kan starte fra en annen arbeidsmappe.

## Verktøy for Copilot

- `save_note` lagrer et nytt minne og returnerer ID-en. En eksisterende ID oppdaterer samme notat.
- `search_notes` søker i felles minner og minnene til det angitte repoet. Uten repo-ID søker det bare i felles minner. Returner korte utdrag med ID, omfang og kilde.
- `get_note` henter originalteksten etter ID med samme avgrensning som søket.

## Ferdig når

1. Implementer og kjør en ende-til-ende-test via MCP med en midlertidig datamappe. Fra repo A lagrer klienten ett felles og ett prosjektlokalt notat. Start serveren på nytt fra en annen arbeidsmappe. Fra repo B skal klienten finne og lese fellesnotatet. Det lokale notatet skal bare kunne søkes opp og leses fra A.
2. Test at manuell redigering og sletting gjenspeiles i søket, og at indeksen kan bygges opp igjen uten tap av notater.
3. Skriv en kort README med de faktiske kommandoene for installasjon, kjøring og test. Vis hvordan serveren registreres på brukernivå i VS Code med en startkommando som fungerer fra begge repoer. Ta med en kort Copilot-instruks og to eksempelmeldinger som lar meg prøve lagring i A og gjenfinning i en ny chat i B.

Følg repoets AGENTS.md hvis den finnes. Gjør endringene i små steg. Avslutt med en kort filoversikt, testresultatene og eventuelle steg jeg selv må utføre i VS Code.
