FEDE AI EVOLVED — PAPER
=======================

Questa versione parte dal progetto FEDE AI originale e mantiene la modalità PAPER.

Evoluzioni incluse
------------------
1. Pump Intelligence: punteggio euristico 0-100 basato su accelerazione volume,
   attività transazionale, pressione acquisti, variazione prezzo, liquidità ed età.
2. Whale concentration: usa Solana RPC getTokenLargestAccounts/getTokenSupply per
   stimare la concentrazione dei primi 10 token account. Non identifica i proprietari
   e non dimostra flussi di acquisto/vendita dei whale. Dati assenti restano sconosciuti.
3. Market regime: classifica il paniere analizzato come espansione, contrazione,
   rimbalzo, pullback o laterale/misto. È un regime del paniere scansionato, non
   una previsione dell'intero mercato Solana.
4. Trade learning: salva le caratteristiche all'ingresso e il P/L realizzato alla
   chiusura; usa campioni sufficienti per una piccola correzione del ranking.
5. Smart entry ranking: combina pump score, accelerazione, timing e regime; non
   impone una soglia minima fissa di punteggio.
6. Volatility-aware exits: adatta la soglia d'uscita alla volatilità e aggiunge
   un trailing profit dinamico basato sul massimo registrato.

Limiti importanti
-----------------
- Non esiste un'IA che conosce o prevede con certezza il futuro dei token.
- La concentrazione dei top account è una misura proxy; per monitorare identità e
  flussi dei wallet whale serve un provider indicizzato (ad es. Helius) e una
  successiva integrazione dedicata.
- Le nuove metriche sono euristiche e vanno validate con molte operazioni PAPER,
  commissioni e slippage inclusi. Non garantiscono profitti.
- Sono rimossi i blocchi di drawdown giornaliero, numero massimo posizioni,
  numero massimo acquisti per scansione e soglia fissa MIN_SCORE. Gli acquisti
  restano limitati dal saldo PAPER, dal controllo duplicati e dai controlli tecnici
  di mercato/sicurezza già presenti.
- Trading reale resta disabilitato: questo progetto simula gli ordini.

Avvio
-----
Il repository contiene già .github/workflows/bot.yml. Non serve creare un altro
workflow se si usa quello presente. Configurare i GitHub Actions Secrets richiesti
nel workflow (BOT_TOKEN e ADMIN_USER_ID; eventuali altri secret solo se previsti).
