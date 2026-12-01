# Bot Telegram – Listino olio Borsa Merci di Bari

Controlla il listino settimanale della Camera di Commercio di Bari
(https://www.ba.camcom.it/info/listino-olio-2026), legge i prezzi dal PDF
e te li manda su Telegram, ogni settimana o una volta al mese.

Gira gratis su GitHub Actions: niente server, niente PC acceso.

## Comandi

| Comando | Cosa fa |
|---|---|
| `/start` | iscrizione (frequenza predefinita: settimanale) |
| `/settimanale` / `/mensile` | sceglie ogni quanto ricevere il listino |
| `/ultimo` | ultima rilevazione con le variazioni e il PDF ufficiale |
| `/storico` (o `/storico 20`) | andamento delle voci seguite |
| `/voci` | tutte le voci del listino, numerate |
| `/segui 3` | segue la voce n. 3 dell'elenco `/voci` (se già seguita, la toglie) |
| `/stop` | sospende gli invii |

Voci seguite all'inizio: tutte le "Extra Vergine" e le olive Coratina.

Il bot non è sempre acceso: si sveglia ogni 30 minuti (dalle 7 alle 23 circa),
quindi **le risposte ai comandi arrivano entro mezz'ora**.

## Messa online (15 minuti)

### 1. Crea il bot su Telegram
1. Apri Telegram e cerca **@BotFather**.
2. Scrivi `/newbot`, scegli un nome e uno username (deve finire con `bot`).
3. BotFather ti dà un **token** tipo `123456:ABC-...`: tienilo da parte, è una password.
4. (Facoltativo) `/setcommands` e incolla:
   ```
   ultimo - Ultima rilevazione
   storico - Andamento dei prezzi
   settimanale - Ricevi ogni settimana
   mensile - Ricevi ogni mese
   voci - Elenco delle voci
   segui - Segui o smetti di seguire una voce
   stop - Sospendi gli invii
   aiuto - Aiuto
   ```

### 2. Crea il repository su GitHub
1. Su github.com → **New repository** → nome a piacere, **Private** (il file
   `state.json` contiene gli ID delle chat iscritte).
2. Carica tutti i file di questa cartella, compresa `.github/workflows/olio.yml`
   (con "Add file → Upload files" puoi trascinare la cartella intera).

### 3. Inserisci il token
Nel repository: **Settings → Secrets and variables → Actions → New repository secret**
- Nome: `TELEGRAM_TOKEN` – Valore: il token di BotFather.

### 4. Permessi e primo avvio
1. **Settings → Actions → General → Workflow permissions** → seleziona
   **Read and write permissions** → Save (serve per salvare lo storico).
2. Su Telegram apri il tuo bot e scrivi `/start`.
3. Su GitHub: **Actions → Bot listino olio → Run workflow**.

Al primo avvio il bot scarica le ultime 12 rilevazioni, così `/storico` ha già dei dati.
Dopo un minuto circa ti arriva il messaggio di benvenuto. Poi prova `/ultimo` e `/voci`
(la risposta arriva al giro successivo, o rilancia a mano "Run workflow").

### Renderlo privato (facoltativo)
Chiunque trovi lo username del bot può iscriversi. Per limitarlo a te:
scrivi qualcosa al bot, poi crea il secret `ALLOWED_CHAT_IDS` con il tuo chat_id
(per scoprirlo: con il secret impostato su un valore qualsiasi, es. `0`, il bot
risponde a chiunque scriva "Bot privato. Il tuo chat_id è …"). Più ID vanno
separati da virgola, ad es. per aggiungere un gruppo.

## Costi
Con un repository privato GitHub regala 2.000 minuti al mese di Actions:
questo bot ne usa circa 1.000. Se vuoi stare più largo, nel file
`.github/workflows/olio.yml` cambia `*/30` in `0` (un giro all'ora).

## Se qualcosa non va
- **Le voci hanno nomi strani o mancano**: il PDF può cambiare impaginazione.
  Scarica un PDF, installa le dipendenze (`pip install -r requirements.txt`) e lancia
  `python olio_bot.py --test-pdf mer-olio-24.11.2026.pdf` per vedere cosa legge.
  Poi mandami l'output e sistemo la lettura.
- **Cambio anno**: il bot cerca da solo la pagina `listino-olio-AAAA` del nuovo anno;
  se il sito cambia struttura prova gli indirizzi standard dei PDF del martedì.
- **GitHub disattiva i workflow pianificati** nei repository senza attività per 60 giorni:
  il bot salva lo stato ogni settimana, quindi di norma resta attivo. Se si ferma,
  riattivalo da Actions.
