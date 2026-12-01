# Fase 1b: protocol preregistrat de viabilitat

> Escrit i fixat **abans** de calcular cap previsió històrica (2026-11-30). Qualsevol canvi posterior s'ha d'anotar a la secció 9 amb la data i el motiu, i els resultats s'han de reportar tant amb el protocol original com amb el modificat.

## 1. Pregunta

Kronos aporta valor per sobre d'alternatives simples, **fora de mostra i després de costos**, en algun dels dos usos previstos?

- **Mode A, timing d'un sol actiu:** entrar o no en 4GLD (or), SXR8 (S&P 500) i EUNL (MSCI World).
- **Mode B, rotació:** ordenar els 19 ETF sectorials STOXX Europe 600 d'iShares (Xetra, EUR, dades des del 2008) i quedar-se amb els 3 millors.

## 2. Dades i previsions

- Preus diaris ajustats de Yahoo (`kt fetch`), validats a la fase 1.
- **Graella de decisions:** una data cada 5 sessions d'Xetra, començant el 2018-01-02. És la mateixa per a tots els actius.
- **Kronos-small** amb les revisions de Hugging Face fixades a `config/default.yaml`: `lookback` 400, `T` 1.0, `top_p` 0.9, `seed` 42, **20 camins** per previsió i horitzó de 15 sessions.
- **Bootstrap** (camí aleatori que remostreja les espelmes de les últimes 250 sessions) amb 20 camins: és el model probabilístic de referència.
- Totes les previsions passen per `timeguard.forecast_at`, cobert pels tests anti look-ahead i recursiu.
- **Lookback fixat a 400 abans de veure resultats.** A la fase 1 s'ha vist que la previsió de Kronos depèn molt del lookback: per al mateix dia, 400 dona +1,7 % i 256 dona +9,9 %. Kronos normalitza cada finestra amb la mitjana i la desviació dels nivells de preu, i el seu "retorn a la mitjana" depèn de la finestra. No s'ajustarà el lookback als resultats.

## 3. Períodes

| Període | Dates | Ús |
|---|---|---|
| `pre` | 2018-01-02 → 2025-08-31 | Té potència estadística, però **pot estar contaminat**: no se sap fins quan arriben les dades d'entrenament de Kronos. La contaminació afavoriria Kronos. |
| `holdout` | 2025-09-01 → últim tancament amb 15 sessions de futur | Net del tot (posterior a la publicació de Kronos), però curt: unes 60 dates. |

Conseqüència: si Kronos falla al `pre`, no té valor. Si guanya al `pre`, també ha d'apuntar en la mateixa direcció al `holdout`.

## 4. Senyals (sense cap paràmetre ajustat)

- **Puntuació de Kronos i del bootstrap:** retorn esperat a h sessions, la mitjana dels camins.
- **Mode A:** comprat de l'obertura de t+1 a l'obertura següent a la propera decisió si la puntuació és > 0; si no, fora del mercat.
- **Mode B:** els 3 ETF amb millor puntuació, a pes igual, rebalancejats a cada decisió.
- **Baselines:**
  - sempre comprat (buy & hold) i pes igual en tot l'univers,
  - momentum de 63 i 252 sessions,
  - preu sobre la SMA200,
  - reversió a la mitjana de 400 sessions (menys el z-score del preu dins la finestra on Kronos normalitza).
- **Costos per costat** a partir del perfil `myinvestor`, que **no està verificat**: spread 10 + slippage 5 + 3 € sobre el nominal.
  - Mode A: 4.000 €, 22,5 pb.
  - Mode B: 3.333 €, 24 pb.

## 5. Mètriques

- **Encert direccional:** el signe de la puntuació coincideix amb el signe del retorn realitzat de tancament a tancament a h sessions.
- **Calibració:**
  - CRPS de la distribució de retorns a h, on més baix és millor,
  - cobertura de la banda del 10 % al 90 %, que hauria de ser 0,80,
  - Brier de P(puja),
  - histograma PIT.
- **Rànquing:** RankIC (correlació de Spearman entre la puntuació i el retorn realitzat entre els 19 sectors, per data).
- **Estratègies:** CAGR, volatilitat, Sharpe, caiguda màxima i operacions, tot net de costos.
- **Inferència:**
  - Les observacions se solapen (horitzó de 15 sessions amb decisions cada 5), així que tots els tests fan servir la t de **Newey-West** amb 3 retards sobre la sèrie per data.
  - Els tests són unilaterals.

## 6. Tests de decisió (horitzó principal h = 15)

| Test | Hipòtesi alternativa | Conjunt |
|---|---|---|
| `direction_timing` | encert(Kronos) − encert(sempre puja) > 0 | mode A |
| `crps_vs_bootstrap` | CRPS(bootstrap) − CRPS(Kronos) > 0 | tots |
| `rank_ic_rotation` | RankIC mitjà de Kronos > 0 | mode B |

- **Correcció de Holm** sobre els tres p-valors del `pre`, amb α = 0,05.
- Un test **passa estadísticament** si el p ajustat del `pre` és < 0,05 **i** l'estimació del `holdout` és > 0.
- **Comprovació econòmica:**
  - Per a `direction_timing`: el Sharpe net de la cartera A de Kronos (pes igual dels 3 actius) ≥ el millor Sharpe entre sempre comprat, momentum63, SMA200 i reversió400, al `pre`.
  - Per a `rank_ic_rotation`: el Sharpe net de B:kronos ≥ el millor entre pes igual, momentum63, momentum252, SMA200 i reversió400, al `pre`.
- **Veredicte:**
  - **VIABLE:** `direction_timing` o `rank_ic_rotation` passa estadísticament **i** econòmicament. La fase 2 es construeix al voltant de Kronos.
  - **FILTER_ONLY:** passa algun test estadístic (incloent-hi la calibració) però cap d'econòmic. Kronos quedaria, com a molt, com a filtre secundari.
  - **NOT_VIABLE:** cap test no passa. El sistema passa a ser tècnic i de momentum, tal com diu `ARCHITECTURE.md`.
- **Només informatius, sense pes en la decisió:**
  - l'horitzó de 5 sessions,
  - IC(Kronos) − IC(momentum63) i IC(Kronos) − IC(reversió400),
  - encert de Kronos contra momentum, SMA i reversió,
  - correlació de rang entre la puntuació de Kronos i la de reversió400 (si és alta, Kronos és sobretot un "retorn a la mitjana de la finestra").

## 7. Limitacions conegudes

- Costos de broker provisionals. Alguns sectors (Media, Retail, Financial Services) es negocien poc, i el seu spread real pot ser més alt.
- Els ETF sectorials són de distribució; els preus estan ajustats per dividends.
- 20 camins per previsió és poc per a les cues. Per a la mitjana i el CRPS és suficient, i el bootstrap fa servir el mateix nombre.
- El "setup tècnic" de la fase 2 encara no existeix: aquí el representen el momentum i la SMA.

## 8. Càlcul

- Kronos-small en CPU (servidor, 2 vCPU) tarda uns **48 s per previsió** amb 20 camins i lookback 400.
  - `holdout`: unes 63 dates × 22 actius ≈ 1.400 previsions ≈ **18 h**.
  - `pre`: unes 395 dates × 22 actius ≈ 8.700 previsions ≈ **5 dies**, o unes poques hores en una GPU llogada.
- El precàlcul es pot reprendre si s'atura (`make precompute`) i desa les previsions a `var/forecasts/`.
- Ordre: primer el `holdout`, després el `pre`.

## 9. Registre de canvis al protocol

- **2026-12-01: precàlcul del `pre` aturat** (unes 2.900 de 8.700 previsions fetes). Motiu: amb el `holdout` complet, les tres estimacions del `holdout` són negatives. La regla de la secció 6 exigeix `holdout` > 0 perquè un test passi, així que cap resultat del `pre` podia canviar el veredicte. Decisió de l'usuari. El protocol no s'ha modificat; només s'ha deixat de calcular una part que ja no podia influir en la decisió.

## 10. Resultat (2026-12-01)

**Veredicte: NOT_VIABLE.** Informe intermedi a `reports/output/viability_holdout/` (fora del repositori).

Holdout (2025-09-05 → 2026-11-25, h = 15, unes 60 dates):

| Test | Kronos | Referència |
|---|---|---|
| `direction_timing` (encert, mode A) | 39,7 % | sempre puja: 60,9 % |
| `crps_vs_bootstrap` (CRPS, més baix és millor) | 0,067 | bootstrap: 0,026; previsió plana: 0,035 |
| `rank_ic_rotation` (RankIC, mode B) | −0,066 | bootstrap: +0,105 |
| Cobertura de la banda del 80 % | 23 % | bootstrap: 73 % |
| Sharpe net, cartera A | 0,26 | sempre comprat: 0,92; momentum63: 1,12 |
| Sharpe net, cartera B | −0,47 | pes igual: 0,99; momentum252: 0,88 |

Causa:

- Les previsions de Kronos-small estan dominades per una **reversió forta cap a la mitjana de la finestra d'entrada**. La correlació de rang amb la regla `meanrev400` és de 0,86.
- Amb l'últim preu a més de 2 desviacions per sobre de la mitjana, preveu de mitjana −6 % el primer dia i −15 % a 15 dies.
- Com que el 2025-26 ha estat alcista, Kronos ha estat pessimista gairebé sempre.

Comprovacions fetes per descartar un error nostre:

- El tokenitzador reconstrueix l'últim tancament amb un error d'un 0,3 %.
- El salt es manté igual en totes les variants d'entrada provades: sense volum, amb preus en logaritme, amb finestres de 128, 256 i 512, amb temperatura 0,6 i amb una altra llavor.
- Per tant, és un comportament del model, no de com l'alimentem.

Evidència externa (recerca del 2026-12-01). No s'ha trobat cap registre real ni prova independent fora de mostra que demostri guanys amb Kronos després de costos. Altres persones han trobat el mateix biaix de reversió a la mitjana:

- [issue #422](https://github.com/shiyu-coder/Kronos/issues/422): sobre camins aleatoris amb tendència alcista, preveu caigudes.
- Upadhyay, [arXiv 2611.12141](https://arxiv.org/pdf/2611.12141): troba una correlació de 0,857 amb la regla "mitjana de 400 barres menys preu actual", gairebé igual que el nostre 0,86.
- [issue #375](https://github.com/shiyu-coder/Kronos/issues/375): repeteix el rànquing del paper amb accions dels EUA posteriors al tall d'entrenament, i el senyal no és significatiu.
- No hi ha cap versió comercial: Kronos-large no s'ha publicat.

Conseqüència: Kronos queda fora del sistema. La fase 2 es replanteja com un sistema de regles de tendència (vegeu [`PHASE2.md`](PHASE2.md)).
