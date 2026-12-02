# Fase 2: validació quantitativa d'una política d'inversió

> **Estat: esborrany.** El protocol concret, amb la cartera i les regles personals, és privat (`private/`, fora de git). Aquest document descriu l'eina pública i el mètode.

## 0. D'on venim

La fase 1b va descartar Kronos (vegeu [`PHASE1B.md`](PHASE1B.md), secció 10). Aquestes són les lliçons:

- **No intentem endevinar el preu.** El més útil que pot fer el sistema és mesurar amb rigor si unes regles d'inversió aguanten la història real.
- **Una política d'inversió sol basar-se en supòsits:** escenaris d'estrès amb percentatges fixos, volatilitats d'una distribució normal i hipòtesis de retorn de gestores. Aquí es comproven amb dades.
- **La confiança ha de venir de la robustesa**, no d'un sol número. Totes les variants provades es reporten.

## 1. Què fa l'eina

Donada una política d'inversió descrita en un fitxer local (pesos estratègics, bandes, composició i regles), l'eina:

1. **Simula la cartera de política** amb dades mensuals des del 2000, amb rebalanceig per bandes, mensual, anual o mai.
2. **Mesura cada crisi:** caiguda màxima de pic a vall, durada i recuperació (2001-03, 2007-09, 2011, 2015-16, 2018, 2020 i 2022).
3. **Compara els supòsits d'estrès amb el que va passar de veritat** en cada bloc i cada episodi.
4. **Troba la frontera de risc:** el percentatge de renda variable en què la caiguda històrica toca un límit donat.
5. **Prova senyals macro:**
   - protocols de recessió: atur, diferencials de crèdit i activitat;
   - condicions de "millora": dòlar, tipus i petroli.
   - Per a cadascun: quantes vegades haurien saltat, amb quin retard i quin efecte haurien tingut.
6. **Compara fons actius amb els seus índexs**, nets de costos.
7. **Avalua la qualitat dels substituts:** quant s'assembla cada sèrie llarga al fons real durant el període en què coincideixen.
8. **Prova un filtre de tendència sobre la renda variable** (exploratori), amb retard d'execució per traspàs.

## 2. Dades (totes gratuïtes)

| Font | Què | Des de |
|---|---|---|
| MSCI (nivells de final de mes, net, EUR) | World, EMU, Japan, EM, World Value | 2000-12 (Value 1999-12) |
| Yahoo | Fons per ISIN (sovint des del 2018), ETF, or, divises, índexs | variable |
| FRED | Atur setmanal dels EUA, diferencials, CFNAI, tipus, dòlar, Brent, IPC, recessions NBER | 1967-1999 segons la sèrie |

Limitacions conegudes:

- **Les dades mensuals subestimen les caigudes de dins del mes.** Es quantifica la diferència amb dades diàries des del 2009.
- **El diferencial de deute de qualitat d'ICE només té 3 anys a FRED**, i el PMI compost no és gratuït. Es fan servir substituts fixats abans de mirar els resultats.
- **Els substituts de renda fixa abans del 2008 són sintètics**, construïts a partir de tipus d'interès.

## 3. Mètode

- **Protocol preregistrat:** cada hipòtesi, com es prova i què voldria dir cada resultat, abans de calcular res.
- **Res de look-ahead:** els senyals es calculen amb dades publicades fins a la data de decisió, i l'execució es fa amb retard.
- **Etiquetes per hipòtesi:** CONFIRMADA, PARCIAL, REFUTADA o NO VERIFICABLE.
- **Inferència:** Newey-West per a sèries solapades. Bootstrap per blocs per als intervals de les mètriques de cartera.
- **Honestedat:** no s'ajusta cap paràmetre per fer quadrar la política. Els resultats contraris es reporten igual.

## 4. Privacitat

- **El repositori és públic.** La cartera, la política personal, els imports i els informes resultants viuen a `private/` i als fitxers `*.local.yaml`, exclosos de git.
- El codi públic és genèric i no conté cap dada personal.

## 5. Feina

1. Lectors de dades per a MSCI, FRED i fons de Yahoo per ISIN, amb memòria cau a `var/`.
2. Simulador de carteres de política amb bandes, i càlcul d'episodis de crisi i de la frontera de risc.
3. Proves històriques de senyals macro i comparació de fons amb índexs.
4. Tests: anti look-ahead dels senyals, rebalanceig per bandes i càlcul de caigudes.
5. Informe privat i veredicte per hipòtesi. **Aturar-se i esperar el vistiplau** abans de qualsevol canvi a la política.

## 6. Tauler local

`make dashboard` obre un tauler Streamlit a http://localhost:8501, només en local. Té vuit pantalles:

- **Avui:** valor estimat amb preus diaris, pesos contra les bandes, regles i composició.
- **Evolució:** rendiment entre revisions (sense aportacions) contra la cartera de referència, i què ha sumat i restat.
- **Risc:** proves d'estrès amb supòsits fixos, la cartera d'avui a cada crisi des del 2001, i la frontera de risc.
- **Laboratori:** estratègies configurables comparades amb la cartera d'avui i la política.
- **Fons:** costos, fitxa de cada fons contra el seu índex i alternatives.
- **Senyals:** protocols macro amb els valors actuals i què en diu la validació.
- **Previsions i diari:** previsions amb probabilitat, puntuació de Brier i diari de decisions.
- **Experts:** opinions d'experts de YouTube, el seu historial contra la taxa base i el seu escenari aplicat a la cartera ([`EXPERTS.md`](EXPERTS.md)).

El codi és genèric (`src/kronostrading/dashboard/`). La configuració i les revisions personals es llegeixen de `private/portfolio/`.

## 7. Registre de canvis

- **2026-12-01:** substitueix l'esborrany anterior (un sistema de regles de tendència independent). El filtre de tendència passa a ser una hipòtesi exploratòria dins de la validació.
