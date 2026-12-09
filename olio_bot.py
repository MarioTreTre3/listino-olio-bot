#!/usr/bin/env python3
"""
Bot Telegram per il listino dell'olio della Borsa Merci di Bari
(https://www.ba.camcom.it/info/listino-olio-AAAA).

Pensato per girare "a scatti" (es. GitHub Actions ogni 30 minuti):
ad ogni esecuzione
  1. legge i comandi arrivati al bot e risponde;
  2. controlla se è uscito un nuovo listino (PDF) e lo legge;
  3. invia il riepilogo agli iscritti, settimanale o mensile a scelta.

Tutto lo stato (iscritti, preferenze, storico prezzi) sta in state.json.

Uso:
  python olio_bot.py                 # esecuzione normale
  python olio_bot.py --test-pdf F    # mostra cosa legge da un PDF locale
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

# --------------------------------------------------------------------------
# Configurazione
# --------------------------------------------------------------------------
TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
# Facoltativo: elenco di chat_id separati da virgola che possono usare il bot.
ALLOWED = {c.strip() for c in os.environ.get("ALLOWED_CHAT_IDS", "").split(",") if c.strip()}
STATE_FILE = Path(os.environ.get("STATE_FILE", Path(__file__).with_name("state.json")))

TZ = ZoneInfo("Europe/Rome")
BASE = "https://www.ba.camcom.it"
INDEX_URL = BASE + "/info/listino-olio-{year}"
PDF_GUESS = BASE + "/articoli/allegato/{y}/{m:02d}/mer-olio-{d:02d}.{m:02d}.{y}.pdf"
HTTP = {"User-Agent": "Mozilla/5.0 (listino-olio-bot)"}

CHECK_EVERY_HOURS = 2      # ogni quanto cercare un nuovo listino
BACKFILL = 12              # al primo avvio scarica le ultime N rilevazioni
HISTORY_KEEP = 160         # rilevazioni conservate (~3 anni)

# Voci seguite di default (parole che devono comparire tutte nel nome della voce)
DEFAULT_WATCH = [
    ["extra", "vergine"],
    ["coratina"],
]

# --------------------------------------------------------------------------
# Stato
# --------------------------------------------------------------------------

def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"offset": 0, "chats": {}, "listings": {}, "last_check": None}


def save_state(state: dict) -> None:
    dates = sorted(state["listings"])
    for d in dates[:-HISTORY_KEEP]:
        del state["listings"][d]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1),
                          encoding="utf-8")


def today() -> date:
    return datetime.now(TZ).date()

# --------------------------------------------------------------------------
# Lettura del PDF
# --------------------------------------------------------------------------
PRICE = r"(?:\d{1,3}(?:\.\d{3})+,\d{2}|\d{1,4}[.,]\d{2})"
NQ = r"n\.?\s?q\.?"
TOK = rf"(?:{PRICE}|{NQ})"
RE_TWO = re.compile(rf"^(?P<label>.*?)\s+(?P<a>{TOK})(?:\s*[-–/]\s*|\s+)(?P<b>{TOK})\s*$", re.I)
RE_ONE = re.compile(rf"^(?P<label>.*?)\s+(?P<a>{TOK})\s*$", re.I)


def to_float(tok: str):
    tok = tok.strip()
    if re.fullmatch(NQ, tok, re.I):
        return None
    if "," in tok:
        tok = tok.replace(".", "").replace(",", ".")
    return float(tok)


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip(" .:-–")


def parse_text(text: str) -> dict:
    """Trasforma il testo del listino in {voce: {"min", "max", "unit"}}."""
    rows: dict = {}
    unit = "€/kg"
    context = ""
    for raw in text.splitlines():
        line = clean(raw)
        if not line:
            continue
        low = line.lower()
        if re.search(r"q\.?\s?le|quintal", low):
            unit = "€/q.le"
        elif re.search(r"al\s+kg|/\s?kg", low):
            unit = "€/kg"
        m = RE_TWO.match(line) or RE_ONE.match(line)
        if not m or not clean(m.group("label")):
            # riga senza prezzi: titolo di gruppo (es. "Extra Vergine")
            if len(line) < 80:
                context = line
            continue
        label = clean(m.group("label"))
        # righe tipo "acidità max 0,4% 3,70 4,20" sotto un titolo: aggiungo il titolo
        if context and (label[0].islower() or label.lower().startswith(("acidit", "-", "da ", "fino"))):
            label = f"{context} – {label}"
        label = fix_label(label)
        a = to_float(m.group("a"))
        b = to_float(m.group("b")) if m.groupdict().get("b") else a
        base, n = label, 2
        while label in rows:
            label = f"{base} ({n})"
            n += 1
        rows[label] = {"min": a, "max": b, "unit": unit}
    return rows


SEMI = re.compile(r"^.*?– (di (?:arachide|soia|girasole|mais|semi vari).*)$", re.I)


def fix_label(label: str) -> str:
    """Gli oli di semi finiscono sotto il titolo sbagliato: li rinomino."""
    m = SEMI.match(label)
    return f"Olio di semi – {m.group(1)}" if m else label


def pdf_to_text(data: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join((p.extract_text() or "") for p in pdf.pages)

# --------------------------------------------------------------------------
# Ricerca dei nuovi listini
# --------------------------------------------------------------------------
RE_LINK = re.compile(r'href="([^"]*mer-olio-(\d{2})\.(\d{2})\.(\d{4})[^"]*\.pdf)"', re.I)


def find_pdfs(year: int) -> dict:
    """{ 'AAAA-MM-GG': url } dalla pagina indice dell'anno."""
    try:
        r = requests.get(INDEX_URL.format(year=year), headers=HTTP, timeout=30)
        r.raise_for_status()
    except requests.RequestException as e:
        print(f"Indice {year} non raggiungibile: {e}")
        return {}
    out = {}
    for href, d, m, y in RE_LINK.findall(r.text):
        url = href if href.startswith("http") else BASE + href
        out[f"{y}-{m}-{d}"] = url
    return out


def guess_pdfs(since: date) -> dict:
    """Piano B: prova gli URL "standard" dei martedì successivi a `since`."""
    out, d = {}, since + timedelta(days=1)
    while d <= today():
        if d.weekday() == 1:  # martedì
            out[d.isoformat()] = PDF_GUESS.format(y=d.year, m=d.month, d=d.day)
        d += timedelta(days=1)
    return out


def fetch_listing(url: str):
    r = requests.get(url, headers=HTTP, timeout=60)
    if r.status_code != 200 or not r.content.startswith(b"%PDF"):
        return None
    return parse_text(pdf_to_text(r.content))


def update_listings(state: dict, force: bool = False) -> list[str]:
    now = datetime.now(TZ)
    last = state.get("last_check")
    if not force and last and now - datetime.fromisoformat(last) < timedelta(hours=CHECK_EVERY_HOURS):
        return []
    known = state["listings"]
    latest = max(known) if known else None
    # una rilevazione a settimana: se l'ultima ha meno di 7 giorni non serve cercare
    if not force and latest and (today() - date.fromisoformat(latest)).days < 7:
        return []
    state["last_check"] = now.isoformat(timespec="minutes")

    found = find_pdfs(today().year)
    if today().month == 1:
        found.update(find_pdfs(today().year - 1))
    if not found:
        found = guess_pdfs(date.fromisoformat(latest) if latest else today() - timedelta(days=21))

    todo = sorted(d for d in found if d not in known and (latest is None or d > latest))
    if latest is None:
        todo = todo[-BACKFILL:]
    new = []
    for d in todo:
        try:
            rows = fetch_listing(found[d])
        except Exception as e:  # PDF corrotto, rete, ecc.
            print(f"Errore su {found[d]}: {e}")
            continue
        if rows:
            known[d] = {"url": found[d], "rows": rows}
            new.append(d)
            print(f"Nuovo listino {d}: {len(rows)} voci")
        else:
            print(f"Listino {d}: nessuna voce letta da {found[d]}")
    return new

# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------

def tg(method: str, **params):
    wait = params.get("timeout", 0) + 30
    try:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/{method}", json=params, timeout=wait)
        data = r.json()
    except (requests.RequestException, ValueError) as e:  # rete instabile: riprova al giro dopo
        print(f"Telegram {method} non raggiungibile: {e}")
        return {"ok": False}
    if not data.get("ok"):
        print(f"Telegram {method} errore: {data}")
    return data


def send(chat_id, text: str):
    # Telegram accetta max 4096 caratteri per messaggio
    for i in range(0, len(text), 3900):
        tg("sendMessage", chat_id=chat_id, text=text[i:i + 3900], parse_mode="HTML",
           disable_web_page_preview=True)

def send_pdf(chat_id, url: str, d: str):
    """Allega il PDF ufficiale del listino."""
    name = url.rsplit("/", 1)[-1]
    caption = f"📄 Listino ufficiale del {fmt_date(d)}"
    try:
        r = requests.get(url, headers=HTTP, timeout=60)
        r.raise_for_status()
        resp = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendDocument",
                             data={"chat_id": chat_id, "caption": caption},
                             files={"document": (name, r.content, "application/pdf")}, timeout=60)
        if resp.json().get("ok"):
            return
        print(f"sendDocument errore: {resp.text[:200]}")
    except Exception as e:
        print(f"PDF non inviato ({url}): {e}")
    # piano B: Telegram scarica il file da solo
    tg("sendDocument", chat_id=chat_id, document=url, caption=caption)


def send_report(state: dict, cid, chat: dict, d: str, monthly: bool = False):
    send(cid, report(state, chat, d, monthly))
    send_pdf(cid, state["listings"][d]["url"], d)

# --------------------------------------------------------------------------
# Messaggi
# --------------------------------------------------------------------------

def fmt(v) -> str:
    return "n.q." if v is None else f"{v:.2f}".replace(".", ",")


def fmt_date(d: str) -> str:
    return date.fromisoformat(d).strftime("%d/%m/%Y")


def mid(row):
    vals = [v for v in (row.get("min"), row.get("max")) if v is not None]
    return sum(vals) / len(vals) if vals else None


def esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def default_watch(rows: dict) -> list[str]:
    out = []
    for label in rows:
        low = label.lower()
        if any(all(w in low for w in words) for words in DEFAULT_WATCH):
            out.append(label)
    return out


def watched(chat: dict, rows: dict) -> list[str]:
    w = chat.get("watch")
    return [l for l in (w if w is not None else default_watch(rows)) if l in rows] or list(rows)[:8]


def listing_before(state: dict, d: str, min_days: int) -> str | None:
    target = date.fromisoformat(d) - timedelta(days=min_days)
    older = [x for x in sorted(state["listings"]) if date.fromisoformat(x) <= target]
    return older[-1] if older else None


def report(state: dict, chat: dict, d: str, monthly: bool = False) -> str:
    cur = state["listings"][d]
    prev_d = listing_before(state, d, 25 if monthly else 1)
    prev = state["listings"][prev_d]["rows"] if prev_d else {}
    title = "Riepilogo mensile" if monthly else "Listino settimanale"
    lines = [f"🫒 <b>{title} olio – Borsa Merci Bari</b>",
             f"Rilevazione del {fmt_date(d)}"]
    if prev_d:
        lines.append(f"<i>Variazioni rispetto al {fmt_date(prev_d)}</i>")
    lines.append("")
    nq = []
    for label in watched(chat, cur["rows"]):
        r = cur["rows"][label]
        if r["min"] is None and r["max"] is None:
            nq.append(esc(label))
            continue
        if r["min"] == r["max"]:
            price = f"{fmt(r['min'])} {r['unit']}"
        else:
            price = f"{fmt(r['min'])}–{fmt(r['max'])} {r['unit']}"
        delta = ""
        a, b = mid(r), mid(prev.get(label, {}))
        if a is not None and b is not None:
            diff = a - b
            if abs(diff) < 0.005:
                delta = " (=)"
            else:
                pct = diff / b * 100 if b else 0
                arrow = "▲" if diff > 0 else "▼"
                delta = f" ({arrow} {'+' if diff > 0 else ''}{fmt(diff)}, {pct:+.1f}%)".replace(".", ",")
        lines.append(f"• <b>{esc(label)}</b>: {price}{delta}")
    if nq:
        lines.append(f"\n<i>Non quotate: {'; '.join(nq)}</i>")
    return "\n".join(lines)


HELP = """🫒 <b>Bot listino olio – Borsa Merci di Bari</b>

/settimanale – ricevi il listino ogni settimana
/mensile – ricevi un riepilogo al mese
/ultimo – mostra l'ultima rilevazione
/storico – andamento delle voci che segui
/voci – elenco delle voci con il numero
/segui 3 – segui la voce n. 3 dell'elenco /voci (se la segui già, la togli)
/stop – non ricevere più messaggi
/aiuto – questo messaggio

<i>Il bot controlla il sito ogni 30 minuti circa: le risposte possono arrivare con un po' di ritardo.</i>"""


def history_text(state: dict, chat: dict, n: int = 10) -> str:
    dates = sorted(state["listings"])[-n:]
    if not dates:
        return "Nessuna rilevazione ancora disponibile."
    latest_rows = state["listings"][dates[-1]]["rows"]
    out = ["📈 <b>Storico</b> (media min/max)"]
    for label in watched(chat, latest_rows):
        out.append(f"\n<b>{esc(label)}</b>")
        for d in dates:
            r = state["listings"][d]["rows"].get(label)
            v = mid(r) if r else None
            out.append(f"<code>{date.fromisoformat(d).strftime('%d/%m/%y')}  {fmt(v):>7}</code>")
    return "\n".join(out)


def voci_text(state: dict, chat: dict) -> str:
    if not state["listings"]:
        return "Nessuna rilevazione ancora disponibile."
    rows = state["listings"][max(state["listings"])]["rows"]
    w = set(watched(chat, rows))
    out = ["<b>Voci del listino</b> (✅ = seguita)\nUsa /segui N per aggiungere o togliere.\n"]
    for i, label in enumerate(rows, 1):
        out.append(f"{'✅' if label in w else '▫️'} {i}. {esc(label)}")
    return "\n".join(out)

# --------------------------------------------------------------------------
# Comandi
# --------------------------------------------------------------------------

def handle_updates(state: dict, wait: int = 0) -> None:
    data = tg("getUpdates", offset=state.get("offset", 0), timeout=wait)
    if wait:  # modalità sempre accesa: niente log a ogni giro
        for upd in data.get("result", []):
            state["offset"] = upd["update_id"] + 1
            msg = upd.get("message") or upd.get("edited_message")
            if msg and "text" in msg:
                cid = str(msg["chat"]["id"])
                if ALLOWED and cid not in ALLOWED:
                    send(cid, f"Bot privato. Il tuo chat_id è <code>{cid}</code>.")
                else:
                    handle_command(state, cid, msg["text"].strip())
        return
    print(f"Messaggi ricevuti: {len(data.get('result', []))} (ok={data.get('ok')})")
    if not data.get("result"):
        wh = tg("getWebhookInfo").get("result", {})
        print(f"Webhook: {wh.get('url') or 'nessuno'}, in attesa: {wh.get('pending_update_count')}")
    for upd in data.get("result", []):
        state["offset"] = upd["update_id"] + 1
        msg = upd.get("message") or upd.get("edited_message")
        if not msg or "text" not in msg:
            continue
        cid = str(msg["chat"]["id"])
        if ALLOWED and cid not in ALLOWED:
            send(cid, f"Bot privato. Il tuo chat_id è <code>{cid}</code>.")
            continue
        handle_command(state, cid, msg["text"].strip())


def handle_command(state: dict, cid: str, text: str) -> None:
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    chats = state["chats"]
    latest = max(state["listings"]) if state["listings"] else None
    chat = chats.setdefault(cid, {"freq": "settimanale", "active": True,
                                  "watch": None, "last_sent": latest})

    if cmd in ("/start", "/aiuto", "/help"):
        chat["active"] = True
        if cmd == "/start" and latest:
            chat["last_sent"] = latest  # non reinviare subito l'ultimo
        send(cid, HELP + f"\n\nFrequenza attuale: <b>{chat['freq']}</b>")
    elif cmd in ("/settimanale", "/mensile"):
        chat["freq"] = cmd[1:]
        chat["active"] = True
        send(cid, f"Ok, riceverai il listino con frequenza <b>{chat['freq']}</b>.")
    elif cmd == "/stop":
        chat["active"] = False
        send(cid, "Iscrizione sospesa. Scrivi /start per riattivarla.")
    elif cmd == "/ultimo":
        if latest:
            send_report(state, cid, chat, latest)
        else:
            send(cid, "Nessuna rilevazione ancora disponibile.")
    elif cmd == "/storico":
        n = int(arg) if arg.strip().isdigit() else 10
        send(cid, history_text(state, chat, min(n, 52)))
    elif cmd == "/voci":
        send(cid, voci_text(state, chat))
    elif cmd == "/segui":
        if not latest or not arg.strip().isdigit():
            send(cid, "Uso: /segui N (il numero lo trovi con /voci)")
            return
        rows = list(state["listings"][latest]["rows"])
        i = int(arg) - 1
        if not 0 <= i < len(rows):
            send(cid, "Numero non valido, controlla /voci.")
            return
        w = watched(chat, state["listings"][latest]["rows"]) if chat.get("watch") is None else chat["watch"]
        label = rows[i]
        if label in w:
            w.remove(label)
            send(cid, f"Non segui più: {esc(label)}")
        else:
            w.append(label)
            send(cid, f"Ora segui: {esc(label)}")
        chat["watch"] = w
    else:
        send(cid, "Comando non riconosciuto. Scrivi /aiuto.")

# --------------------------------------------------------------------------
# Invii periodici
# --------------------------------------------------------------------------

def notify(state: dict) -> None:
    if not state["listings"]:
        return
    latest = max(state["listings"])
    for cid, chat in state["chats"].items():
        if not chat.get("active"):
            continue
        last = chat.get("last_sent")
        if last and last >= latest:
            continue
        if chat["freq"] == "settimanale":
            send_report(state, cid, chat, latest)
            chat["last_sent"] = latest
        elif chat["freq"] == "mensile":
            # primo listino di un nuovo mese -> riepilogo
            if last is None or latest[:7] > last[:7]:
                send_report(state, cid, chat, latest, monthly=True)
                chat["last_sent"] = latest

# --------------------------------------------------------------------------

def daemon() -> None:
    """Ciclo infinito: risposte immediate ai comandi, controllo listino ogni 2 ore."""
    import time
    me = tg("getMe").get("result", {})
    print(f"Bot @{me.get('username')} avviato in modalità sempre accesa", flush=True)
    tg("deleteWebhook")
    state = load_state()
    while True:
        try:
            new = update_listings(state)
            if new:
                print(f"Nuovi listini: {new}", flush=True)
            handle_updates(state, wait=50)   # attende fino a 50 s un messaggio
            notify(state)
            save_state(state)
        except Exception as e:
            print(f"Errore: {e}", flush=True)
            time.sleep(15)

# --------------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test-pdf", help="mostra le voci lette da un PDF locale")
    ap.add_argument("--force", action="store_true", help="cerca subito nuovi listini")
    ap.add_argument("--daemon", action="store_true",
                    help="resta sempre acceso e risponde subito ai comandi (per un server)")
    args = ap.parse_args()

    if args.test_pdf:
        rows = parse_text(pdf_to_text(Path(args.test_pdf).read_bytes()))
        for label, r in rows.items():
            print(f"{label:70.70}  {fmt(r['min']):>7} {fmt(r['max']):>7} {r['unit']}")
        print(f"\n{len(rows)} voci")
        return

    if not TOKEN:
        sys.exit("Manca la variabile TELEGRAM_TOKEN")
    if args.daemon:
        return daemon()
    state = load_state()
    me = tg("getMe").get("result", {})
    print(f"Bot: @{me.get('username')}")
    for step in (lambda: update_listings(state, force=args.force),
                 lambda: handle_updates(state),
                 lambda: notify(state)):
        try:
            step()
        except Exception as e:  # un errore di rete non deve far fallire tutto il giro
            print(f"Errore (riprovo al prossimo giro): {e}")
    save_state(state)


if __name__ == "__main__":
    main()
