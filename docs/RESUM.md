# KronosTrading: resum del projecte

> Document viu. Recull la finalitat, les decisions preses, el que s'ha descartat i el full de ruta.
>
> **Actualització 2026-12-01:** la fase 1b ha descartat Kronos (veredicte NOT_VIABLE, vegeu [`PHASE1B.md`](PHASE1B.md), secció 10). Les seccions 1 i 2 encara descriuen el disseny original amb Kronos; el nou disseny és a [`PHASE2.md`](PHASE2.md).
> Detalls tècnics: [`ARCHITECTURE.md`](ARCHITECTURE.md). Eines externes: [`TOOLS.md`](TOOLS.md).

## 1. Finalitat

Un **sistema d'avisos de swing trading** en espelmes diàries per a **ETF i ETC** (or, índexs, sectors) i, més endavant, **accions de baixa volatilitat**.

- **No executa ordres.** Cada dia, després del tancament, busca bones entrades i envia per Telegram un **pla d'operació complet**:
  - entrada, stop, objectiu i mida de la posició,
  - relació benefici/risc (R:R),
  - probabilitat de tocar l'objectiu abans que el stop,
  - valor esperat net de costos.
- **L'usuari decideix i executa a mà** des de TradingView, MyInvestor o Revolut. El stop es posa al broker, si ho permet, o es gestiona a mà quan arriba l'avís.
- **Kronos** és el model que fa les previsions. És un model obert, publicat a AAAI 2026 i entrenat amb espelmes de 45 borses. Genera diversos camins futurs possibles i d'aquí traiem la probabilitat i el valor esperat de cada operació.
- **Principi rector:** mesurar honestament abans de creure res. Cap model garanteix beneficis. Si Kronos no supera alternatives simples després de costos, es dirà clarament.

## 2. Decisions preses

### Operativa i capital

- Capital orientatiu de **10.000 €** i **100 € de risc per operació** (1%).
- Només posicions llargues.
- Màxim **40% del capital en una sola posició**, **300 € de risc obert total** i **3 posicions alhora**.
- Kill switch: si el compte cau un 10% des del màxim, el sistema deixa de proposar entrades.
- Conseqüència: amb actius lents, el que limita és el capital, no el risc. Seran **2 o 3 posicions com a màxim**, així que el sistema ha de ser **selectiu**.

### Instruments

- **Totalment configurables** a `config/default.yaml`.
- Inicials, pendents de verificar si estan disponibles al broker: **Xetra-Gold (4GLD)**, **S&P 500 (SXR8)** i **MSCI World (EUNL)**, tots en EUR.
- Com a minorista a Espanya no es poden comprar ETF americans com GLD. GLD només serveix per allargar l'històric de recerca.

### Execució i stops

- La decisió es pren al tancament i l'entrada es fa a l'**obertura de l'endemà**.
- **Dos modes de stop:**
  - **`close`:** stop manual sobre el tancament diari, i es ven a l'obertura següent. És el valor per defecte.
  - **`intraday`:** ordre stop al broker, si el broker l'accepta.
- El backtest simula exactament el mode que es faci servir, gaps inclosos.
- Comissions de MyInvestor i Revolut com a perfils configurables. Són **provisionals** (`verified: false`) fins que es verifiquin.

### Metodologia (obligatòria)

- **Test anti look-ahead:** el senyal no pot canviar si es contaminen les dades futures.
- **Test recursiu:** el senyal no pot canviar segons quant històric es carregui. És una idea agafada de freqtrade.
- **Walk-forward:** els paràmetres s'ajusten només en finestres d'entrenament i s'avaluen fora de mostra. A més, hi ha un **tram final reservat a partir del setembre de 2025** que no es fa servir mai per ajustar res.
- No se sap fins a quina data arriben les dades amb què es va entrenar Kronos. Per això el període posterior a l'agost de 2025 es reporta per separat: és l'únic que segur que no ha vist.
- **Sempre comparat** amb un model ingenu, una mitjana mòbil, el momentum, el buy & hold de cada actiu i el buy & hold de l'índex.
- **Cap llindar fixat a dit.** Els llindars surten del valor esperat i de la calibració mesurats en les finestres d'entrenament.

### Arquitectura en tres capes

1. **Univers (mensual):** quins actius són elegibles.
2. **Règim (setmanal o diari):** tendència de l'índex i sèries macro de FRED (tipus reals, crèdit, corba de tipus, divisa), més el calendari d'esdeveniments (Fed, BCE, IPC, resultats).
3. **Setup i timing (diari):** un setup tècnic de tendència i retrocés genera candidats, Kronos els puntua, i s'apliquen filtres de cost i de volatilitat.

### Dos modes d'estratègia a comparar

- **A. Timing d'un sol actiu**, per exemple quan entrar a l'or. **El paper de Kronos no ho valida.**
- **B. Rotació entre uns 20–30 ETF:** quedar-se amb els 2 o 3 millors segons la previsió. És l'ús que el paper de Kronos sí que avala amb la mètrica RankIC.

### Fonamentals

- **ETF i ETC:** els "fonamentals" són **macro**. Serveixen per detectar el règim de mercat, no per triar el dia d'entrada.
- **Accions:** filtre de qualitat trimestral fet a mà amb eines externes. No es reivindicarà cap resultat de backtest per a aquest filtre, perquè per fer-lo bé calen dades històriques tal com eren en cada moment, i no les tenim.

### Infraestructura

- **Servidor a Hetzner:** Ubuntu 24.04, 4 vCPU i 8 GB de RAM, sense GPU. Serveix per descarregar dades, calcular senyals i enviar avisos.
- **El servidor no té cap clau amb permisos per operar.** Si algú hi entrés, no podria moure diners.
- Els backtests pesats es faran en una **GPU llogada per hores**. Les previsions es calculen una sola vegada, es desen i es reutilitzen.
- **Dades gratuïtes:** Yahoo i Stooq per als preus, FRED per al macro.

### Eines complementàries

Detall a [`TOOLS.md`](TOOLS.md).

- **TradingView (pla gratuït):**
  - per revisar els gràfics,
  - amb un indicador Pine que reprodueix les regles tècniques,
  - el Strategy Tester com a auditoria independent del setup,
  - les poques alertes del pla gratuït reservades als stops de les posicions obertes.
- **justETF** per triar els ETF.
- **quantstats** per als informes.
- **vectorbt** per explorar variants del setup.
- **Portfolio Performance** per a la cartera real i la fiscalitat.
- **Claude** com a context qualitatiu opcional.
- **Opcionals:** OpenBB, Qlib, Chronos, TimesFM, Morningstar o Koyfin, i EODHD de pagament.

## 3. Què s'ha descartat i per què

| Descartat | Motiu |
|---|---|
| Execució automàtica (CCXT, IBKR) | S'opera a mà. A més, el servidor queda sense credencials que permetin operar. |
| Cripto | Fora d'abast. El focus és ETF i swing trading. |
| Interfície web pròpia | TradingView i Telegram ja fan aquesta feina. |
| Base de dades de fonamentals pròpia | Les eines externes ho fan millor i les APIs bones són cares. |
| RD-Agent (factors generats per IA) | Amb un univers petit troba casualitats. A més executa codi generat per un LLM. |
| TradingAgents, ai-hedge-fund | No són deterministes, i el backtest queda contaminat pel que el LLM ja sap. |
| Serveis de senyals "amb IA" | Opacs, no es poden validar. |
| hummingbot, NautilusTrader | Market making o motor d'execució professional: no és el nostre cas. |
| El llindar de "70 camins de 100" | No té cap base al paper de Kronos. |
| Kronos-large | No és públic. |

## 4. Full de ruta

| Fase | Contingut | Estat |
|---|---|---|
| **0** | Esquelet, configuració validada, guia i scripts per al servidor Hetzner, documentació | ✅ Fet |
| **1** | Dades (Yahoo/Stooq, cache, calendari de mercat), Kronos amb diverses previsions per actiu, models de referència, tests anti look-ahead i recursiu, gràfic de la previsió sobre espelmes reals | ✅ Fet (2026-11-29) |
| **1b** | **Prova de viabilitat:** modes A i B contra naive, momentum i buy & hold, i calibració. **Si Kronos no aporta valor, el sistema passa a ser tècnic i de momentum.** | ❌ NOT_VIABLE (2026-12-01) |
| **2** | **Replantejada:** sistema de regles de tendència amb mida per volatilitat, validat amb història llarga i proves de robustesa ([`PHASE2.md`](PHASE2.md)) | Esborrany de protocol |
| **3** | Mida de posició i límits, cartera ombra, diari de posicions, avisos per Telegram, execució diària al servidor | — |
| **4** | Opcional: fine-tuning de Kronos amb dades pròpies | — |

Al final de cada fase s'atura la feina per revisar els resultats i donar el vistiplau abans de continuar.

## 5. Pendents per part de l'usuari

1. **Crear el servidor d'Hetzner** seguint [`deploy/hetzner/README.md`](../deploy/hetzner/README.md), i decidir si s'hi instal·la Claude Code (recomanat) o si es passa la sortida de l'script.
   - L'entorn al núvol de desenvolupament no té accés a Hugging Face ni a Yahoo. Per això les execucions reals s'han de fer al servidor.
2. **Verificar** els tickers dels ETF i ETC, si el broker permet stops GTC, i les comissions reals. Llavors es marquen com a verificats a la configuració.
3. **Confirmar** que de moment només es fan servir fonts de dades gratuïtes.
4. Més endavant: una clau gratuïta de FRED i un bot de Telegram.
