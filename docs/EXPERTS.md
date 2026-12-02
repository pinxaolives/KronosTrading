# Opinions d'experts de YouTube

Seguiment de les opinions de mercat dels experts que l'usuari segueix: què diuen, si encerten més que l'atzar i què passaria a la cartera si tinguessin raó. **Cap opinió no mou diners per si sola**: les decisions les marca la política d'inversió.

## Flux

1. **Experts:** `private/experts/experts.local.yaml` (fora de git): nom, canal, idiomes i possibles interessos (bròquer, cursos, fons propi…).
2. **Tria i descàrrega:** la pantalla *Experts* llista els 30 últims vídeos de cada canal actiu (de la pestanya *Vídeos* del canal, més el canal RSS públic, que dona la data exacta i inclou els vídeos curts). Per llistar-los no es demana cap transcripció. Als vídeos antics YouTube només diu «fa 3 mesos»: la data exacta es llegeix de la pàgina del vídeo quan es baixa. L'usuari marca els que vol avaluar i prem *Desar la selecció*: dels nous se'n baixa la transcripció automàtica amb `youtube-transcript-api`, i els baixats que desmarca queden descartats (`skipped: true`). No cal cap clau. Les transcripcions es desen a `private/experts/transcripts/<expert>/` per a ús personal. `make experts-fetch` baixa d'una vegada tots els vídeos nous dels últims 30 dies, sense triar.
3. **Extracció:** el botó *Processa* de la pantalla engega `python -m kronostrading.experts process` en segon pla (`src/kronostrading/experts/extract.py`). Per a cada vídeo pendent, crida Claude Code en mode no interactiu (`claude -p`) amb la sessió de l'usuari (sense clau d'API), **sense cap eina ni servidor MCP** i des d'una carpeta temporal buida: només rep la transcripció, les normes d'aquest document i les afirmacions que ja tenim de l'expert, i respon amb JSON. Cada afirmació es valida amb el mateix model que les escrites a mà; les que no passen es descarten i surten al registre (`private/experts/process.log`). Després el vídeo queda processat (`processed` i `summary`). El model és el per defecte de Claude Code; `KT_CLAUDE_MODEL` el canvia. També es pot fer en una sessió de Claude Code a mà: `make experts-pending` i seguir aquestes convencions.
4. **Resolució:** el tauler (pantalla *Experts*) resol sol les afirmacions sobre preus quan arriba la data. Els esdeveniments (eleccions, decisions de bancs centrals, recessions) es resolen a mà des del tauler.

## Format d'una afirmació

```yaml
- id: expert-20261120-1        # expert-AAAAMMDD-n, únic
  expert: expert               # id de experts.local.yaml
  video: abc123XYZ00           # id del vídeo de YouTube
  said: 2026-11-20             # data de publicació del vídeo
  kind: level                  # direction | level | touch | event | vague
  text: "L'or per sobre de 5.000 $ a finals del 2027"   # paràfrasi curta en català
  instrument: or               # clau de INSTRUMENTS (src/kronostrading/experts/claims.py)
  direction: up                # up = puja / per sobre; down = baixa / per sota
  threshold: 5000              # nivell (level, touch), en la unitat de l'instrument
  magnitude: null              # moviment esperat (direction): % per a preus, punts per a rendiments
  horizon: 2027-12-31          # data límit
  probability: null            # només si l'expert dona una probabilitat explícita
  conviction: alta             # alta | mitjana | baixa, segons com ho diu
  condition: ""                # si és condicional: "si la Fed no abaixa tipus"
  minute: "12:34"              # minut del vídeo
```

Tipus:

- `direction`: l'instrument pujarà o baixarà entre el dia que es diu i l'horitzó.
- `level`: l'instrument estarà per sobre o per sota d'un nivell el dia de l'horitzó.
- `touch`: l'instrument tocarà un nivell en algun moment abans de l'horitzó. Es resol quan passa.
- `event`: un fet comprovable que no és un preu. Es resol a mà.
- `vague`: una opinió de mercat que no es pot comprovar («ve una tempesta perfecta»). Es desa igualment: la proporció d'opinions no verificables de cada expert també és informació.

## Convencions d'extracció

- Només afirmacions sobre mercats, economia o actius. Res de la vida personal de ningú.
- Paràfrasi curta, mai cites llargues de la transcripció.
- Horitzons: «aquest any» = 31/12; «l'any que ve» = 31/12 de l'any següent; «els propers mesos» = 6 mesos; «a curt termini» = 3 mesos; sense cap pista temporal = `vague`.
- Nivells relatius («caurà un 20 %») van a `magnitude` amb signe, amb `kind: direction`.
- Un objectiu de preu sense data («l'or anirà a 5.000») és `touch` amb horitzó d'un any, i es marca a `note`.
- Si l'expert repeteix la mateixa opinió en un altre vídeo, no es duplica, tret que canviï el nivell o la data.
- Cites d'altres persones (un convidat, un banc) només si l'expert les fa seves.
- Si l'actiu no és a `INSTRUMENTS`, es fa servir `event` (es resol a mà) o es proposa afegir l'instrument.

## Puntuació

- **Taxa base:** amb els preus dels 20 anys anteriors al dia que es va dir (sense mirar el futur), quina proporció de finestres de la mateixa durada haurien fet certa l'afirmació. Dir «la borsa pujarà d'aquí a un any» encerta prop del 70 % de les vegades sense saber res.
- **Avantatge** = encerts − taxa base mitjana. Només diu alguna cosa amb unes 20 afirmacions resoltes o més.
- **Brier:** només per a les afirmacions amb probabilitat explícita.

## Impacte a la cartera

La pantalla *Experts* converteix les opinions obertes d'un expert (o la mediana de tots) en un escenari sobre la cartera d'avui: canvi en euros per fons, comparació amb el límit de pèrdua i què diria la regla de bandes després del cop. Els supòsits són simples i es mostren a la pantalla (`src/kronostrading/experts/impact.py`):

- La borsa que l'expert no esmenta segueix la borsa mundial amb la seva beta històrica.
- L'or es mou igual en euros que en dòlars, tret que l'expert parli del dòlar.
- Els bons es mouen amb el bo americà a 10 anys segons una durada aproximada.
- La liquiditat no es mou.
