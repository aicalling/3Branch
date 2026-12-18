# 3Branch

Visualizzazione 3D dell'albero dei commit e dei branch di repository git.

Un piccolo server locale (solo libreria standard di Python) serve una pagina
che mostra tronco e rami come un albero 3D. I repository si aggiungono dalla
pagina col pulsante **+**: il server li clona in `./cache` in forma leggera
(solo cronologia, niente file) usando le credenziali git di chi lo esegue,
quindi funziona sia con repo pubblici sia con repo privati a cui hai accesso.
L'elenco viene salvato in `repos.json` (non versionato).

[![Anteprima](docs/preview.gif)](docs/demo.mp4)

*Clicca l'anteprima per vedere il video completo.*

## Uso

```
python branch_viz.py [--port 8765] [--no-browser]
```

Requisiti: Python 3.9+ e `git` nel PATH.

## Licenza

MIT - Copyright (c) 2026 NZT Solutions. Vedi [LICENSE](LICENSE).
