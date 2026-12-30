"""Fan prediction game with play money only (no real money).
Run this file. Game: http://127.0.0.1:8000   Admin: http://127.0.0.1:8000/admin"""
import hashlib
import json
import os
import secrets
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

FOLDER = os.path.dirname(os.path.abspath(__file__))
SAVE = os.path.join(FOLDER, "data.json")
ADMIN_PIN = "1234"  # CHANGE THIS
SESSION = secrets.token_hex(16)
USERS = {}  # login cookie -> player id
MARGIN = 0.95  # lower value = smaller payouts
MAX_PLAYERS = 16  # places in each fight
SEED = 500  # higher value = odds move more slowly


def load():
    try:
        with open(SAVE, encoding="utf-8") as f:
            data = json.load(f)
            data.setdefault("requests", {})
            data.setdefault("settings", {"deposit_agent_name": "", "deposit_agent_phone": ""})
            return data
    except FileNotFoundError:
        return {"next": 2, "fighters": {}, "players": {},
                "fights": {}, "bets": [], "log": [], "requests": {},
                "settings": {"deposit_agent_name": "", "deposit_agent_phone": ""}}


db = load()


def save():
    with open(SAVE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(db, f)
    os.replace(SAVE + ".tmp", SAVE)


def new_id():
    db["next"] += 1
    return str(db["next"])


def log(kind, player, amount):
    db["log"].append({"time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                      "kind": kind, "player": player, "amount": amount})


def odds(fight_id, fighter):
    """Calculated from the coins bet: the more coins on a fighter, the less he pays."""
    manual = db["fights"][fight_id].get("odds", {}).get(fighter)
    if manual:
        return manual
    bets = [b for b in db["bets"] if b["fight"] == fight_id]
    total = sum(b["amount"] for b in bets)
    mine = sum(b["amount"] for b in bets if b["fighter"] == fighter)
    return max(1.05, round(MARGIN * (total + 2 * SEED) / (mine + SEED), 2))


def number(text):
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise ValueError("Enter a whole number.")
    if not 0 < value <= 1_000_000:
        raise ValueError("Amount must be from 1 to 1,000,000.")
    return value


def hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 100_000).hex()


def account(form):
    """Sign up or log in. Returns the player id."""
    phone = form.get("phone", "").replace(" ", "")
    password = form.get("password", "")
    if phone.startswith("+251"):
        phone = "0" + phone[4:]
    if not (len(phone) == 10 and phone.isdigit() and phone[:2] in ("09", "07")):
        raise ValueError("Enter a phone number like 0912345678.")
    found = next((k for k, p in db["players"].items() if p["name"] == phone and "password" in p), None)
    if form.get("action") == "signup":
        if found:
            raise ValueError("That number already has an account. Log in.")
        if len(password) < 6:
            raise ValueError("Password needs 6 or more characters.")
        found, salt = new_id(), secrets.token_hex(16)
        db["players"][found] = {"name": phone, "coins": 0, "salt": salt,
                                "password": hash_password(password, salt)}
        save()
        return found
    player = db["players"].get(found)
    if not player or not secrets.compare_digest(hash_password(password, player["salt"]), player["password"]):
        raise ValueError("Wrong phone number or password.")
    return found


def request_balance(form):
    """Create a demo deposit or withdrawal request."""
    player_id = form["player"]
    player = db["players"][player_id]
    amount = number(form.get("amount"))
    kind = form.get("kind", "deposit")

    if kind not in ("deposit", "withdrawal"):
        raise ValueError("Invalid request type.")

    requests = db.setdefault("requests", {})
    if any(q["player"] == player_id and q["status"] == "waiting"
           for q in requests.values()):
        raise ValueError("Your last request is still waiting for the admin.")

    proof = form.get("photo", "") if kind == "deposit" else ""
    if kind == "deposit" and not proof.startswith("data:image/jpeg;base64,"):
        raise ValueError("Please upload your deposit payment-proof screenshot.")

    recipient_name = form.get("recipient_name", "").strip()[:60] if kind == "withdrawal" else ""
    recipient_phone = form.get("recipient_phone", "").replace(" ", "")[:20] if kind == "withdrawal" else ""
    if kind == "withdrawal":
        if not recipient_name or not recipient_phone:
            raise ValueError("Enter the recipient name and phone number.")
        if not recipient_phone.isdigit() or len(recipient_phone) not in (9, 10):
            raise ValueError("Enter a valid recipient phone number.")
        if amount > player["coins"]:
            raise ValueError("Not enough virtual balance.")
        player["coins"] -= amount  # reserve virtual coins while admin reviews

    requests[new_id()] = {
        "player": player_id,
        "amount": amount,
        "kind": kind,
        "proof": proof,
        "recipient_name": recipient_name,
        "recipient_phone": recipient_phone,
        "status": "waiting"
    }
    log("request" if kind == "deposit" else "withdrawal_request",
        player["name"], amount)

    return ("Test deposit request sent. Waiting for admin."
            if kind == "deposit"
            else "Test withdrawal request sent. Waiting for admin.")


def bet(form):
    fight_id = form.get("fight", "")
    fight = db["fights"].get(fight_id)
    player = db["players"].get(form.get("player"))
    fighter = form.get("fighter")
    amount = number(form.get("amount"))
    if not fight or fight["status"] != "open" or fighter not in fight["pair"] or not player:
        raise ValueError("Choose your name and a fighter in an open fight.")
    if amount > player["coins"]:
        raise ValueError("Not enough balance.")
    if any(b["fight"] == fight_id and b["player"] == form["player"] and b["fighter"] != fighter
           for b in db["bets"]):
        raise ValueError("You can bet on only one fighter in this fight.")
    taken = {b["player"] for b in db["bets"] if b["fight"] == fight_id}
    if form["player"] not in taken and len(taken) >= MAX_PLAYERS:
        raise ValueError(f"All {MAX_PLAYERS} places are taken.")
    price = odds(fight_id, fighter)  # locked at the moment of the bet
    player["coins"] -= amount
    db["bets"].append({"fight": fight_id, "fighter": fighter, "player": form["player"],
                       "amount": amount, "odds": price})
    log("bet", player["name"], amount)
    return f"Bet placed. If you win you get {int(amount * price)}."


def admin(form):
    action = form.get("action")
    name = form.get("name", "").strip()[:30]
    photo = form.get("photo", "")
    if not photo.startswith("data:image/jpeg;base64,"):
        photo = ""
    if action in ("confirm", "reject"):
        item = db.get("requests", {}).get(form.get("request"))
        if not item or item["status"] != "waiting":
            raise ValueError("That request is already handled.")
        player = db["players"][item["player"]]
        kind = item.get("kind", "deposit")

        if action == "confirm":
            item["status"] = "confirmed"
            if kind == "deposit":
                player["coins"] += item["amount"]
                log("added", player["name"], item["amount"])
            else:
                # Demo withdrawal approval: mark as approved; no real payment is made.
                log("withdrawal_confirmed", player["name"], item["amount"])
        else:
            item["status"] = "rejected"
            if kind == "withdrawal":
                player["coins"] += item["amount"]  # return reserved virtual coins
            log("rejected", player["name"], item["amount"])
    elif action == "save_agent":
        db.setdefault("settings", {})["deposit_agent_name"] = form.get("agent_name", "").strip()[:60]
        db["settings"]["deposit_agent_phone"] = form.get("agent_phone", "").strip()[:20]
        if not db["settings"]["deposit_agent_name"] or not db["settings"]["deposit_agent_phone"]:
            raise ValueError("Enter both the deposit agent name and phone number.")
    elif action == "set_odds":
        fight = db["fights"].get(form.get("fight"))
        if not fight or fight["status"] not in ("open", "closed"):
            raise ValueError("That fight is already finished.")
        manual = {}
        for side, fighter_id in zip(("left", "right"), fight["pair"]):
            text = form.get(side, "").strip().replace(",", ".")
            if not text:
                continue  # empty = automatic
            try:
                value = round(float(text), 2)
            except ValueError:
                raise ValueError("Odds must be a number, like 1.80.")
            if not 1.01 <= value <= 100:
                raise ValueError("Odds must be from 1.01 to 100.")
            manual[fighter_id] = value
        fight["odds"] = manual
    elif action == "delete_old":
        old = [k for k, v in db["fights"].items() if v["status"] in ("done", "cancelled")]
        for fight_id in old:
            for fighter_id in db["fights"].pop(fight_id)["pair"]:
                db["fighters"].pop(fighter_id, None)
        db["bets"] = [b for b in db["bets"] if b["fight"] not in old]
        return f"Deleted {len(old)} old fights."
    elif action == "reset_password":
        player = db["players"].get(form.get("player"))
        password = form.get("password", "")
        if not player or len(password) < 6:
            raise ValueError("Choose a user and a password of 6 or more characters.")
        player["salt"] = secrets.token_hex(16)
        player["password"] = hash_password(password, player["salt"])
        for token in [t for t, p in USERS.items() if p == form["player"]]:
            del USERS[token]
    elif action in ("add_coins", "remove_coins"):
        player = db["players"].get(form.get("player"))
        amount = number(form.get("amount"))
        if not player:
            raise ValueError("Choose a player.")
        if action == "remove_coins" and amount > player["coins"]:
            raise ValueError("Player does not have that much balance.")
        player["coins"] += amount if action == "add_coins" else -amount
        log("added" if action == "add_coins" else "removed", player["name"], amount)
    elif action == "poster":
        names_typed = [form.get("left", "").strip()[:30], form.get("right", "").strip()[:30]]
        if not photo or not all(names_typed):
            raise ValueError("Choose a poster and type both names.")
        fight = db["fights"].get(form.get("fight"))
        if not fight:
            pair = [new_id(), new_id()]
            fight = db["fights"][new_id()] = {"pair": pair, "status": "open", "title": ""}
        fight["poster"] = photo
        for fighter_id, typed in zip(fight["pair"], names_typed):
            db["fighters"][fighter_id] = {"name": typed, "photo": ""}
    elif action in ("close", "settle", "cancel"):
        fight_id = form.get("fight")
        fight = db["fights"].get(fight_id)
        if not fight or fight["status"] in ("done", "cancelled"):
            raise ValueError("That fight is already finished.")
        if action == "close":
            fight["status"] = "closed"
        else:
            winner = form.get("winner")
            if action == "settle" and winner not in fight["pair"]:
                raise ValueError("Choose the winner.")
            for b in db["bets"]:
                if b["fight"] != fight_id:
                    continue
                player = db["players"][b["player"]]
                if action == "cancel":
                    player["coins"] += b["amount"]
                    log("refund", player["name"], b["amount"])
                elif b["fighter"] == winner:
                    prize = int(b["amount"] * b["odds"])
                    player["coins"] += prize
                    log("win", player["name"], prize)
            fight["status"] = "done" if action == "settle" else "cancelled"
    else:
        raise ValueError("Unknown action.")
    return "Saved."


def options(items, selected=""):
    return "".join(f'<option value="{escape(k)}"{" selected" if k == selected else ""}>{escape(v)}</option>'
                   for k, v in items)


def names(table):
    return [(k, v["name"]) for k, v in db[table].items()]


def picture(fighter):
    if fighter["photo"]:
        return f'<img src="{escape(fighter["photo"])}" alt="{escape(fighter["name"])}">'
    return f'<div class="initial">{escape(fighter["name"][0])}</div>'


def layout(message, body):
    return f"""<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Fight Night Picks</title>
<style>
* {{ box-sizing: border-box; }}
body {{ margin: 0; padding: 16px; color: #f4efe6; font-family: sans-serif; min-height: 100vh;
  background: radial-gradient(circle at top, #2b3a55, #0b0d12 45%, #3a0a0d); }}
main {{ max-width: 520px; margin: auto; }}
h1, h2 {{ font-family: Impact, "Arial Narrow", sans-serif; text-transform: uppercase; text-align: center; }}
h1 {{ font-size: 46px; font-weight: 900; margin: 8px 0; }}
a {{ color: #f5b914; }}
.center {{ text-align: center; }}
section, form.box {{ background: #151821; border-radius: 12px; padding: 12px; margin: 12px 0; }}
.ring {{ display: grid; grid-template-columns: 1fr auto 1fr; gap: 8px; align-items: center; text-align: center; }}
.ring.two {{ grid-template-columns: 1fr 1fr; align-items: stretch; margin: 8px 0; }}
.two .card {{ height: 100%; }}
.poster {{ position: relative; }}
.poster img {{ display: block; width: 100%; aspect-ratio: auto; }}
.poster label {{ position: absolute; top: 0; bottom: 0; width: 50%; }}
.win {{ display: block; color: #2ee66b; font-size: 18px; margin-top: 6px; }}
input:disabled + .card {{ opacity: .35; }}
.places {{ text-align: center; font-weight: bold; background: #151821; border: 1px solid #d4a62a;
  border-radius: 8px; padding: 10px; }}
.status {{ display: flex; justify-content: space-between; align-items: center; padding: 8px 4px; font-size: 18px; }}
.light {{ display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin-right: 8px; }}
.light.on {{ background: #2ee66b; box-shadow: 0 0 10px 3px #2ee66b; animation: pulse 1.5s infinite; }}
.light.off {{ background: #ff3b3b; box-shadow: 0 0 8px 2px #ff3b3b; }}
@keyframes pulse {{ 50% {{ opacity: .35; }} }}
.num {{ display: inline-block; min-width: 34px; line-height: 34px; border-radius: 17px; background: #f5c542;
  color: #111; font-weight: bold; padding: 0 6px; }}
.green {{ color: #2ee66b; }}
.vs {{ font: 900 34px Impact, sans-serif; color: #e02b2b; }}
.ring input {{ position: absolute; opacity: 0; width: 1px; }}
.card {{ display: block; border: 3px solid transparent; border-radius: 12px; background: #151821; padding: 8px; }}
input:checked + .card {{ border-color: #f5b914; box-shadow: 0 0 18px #f5b914; }}
input:focus-visible + .card {{ outline: 2px solid white; }}
.card h2 {{ font-size: 24px; font-weight: normal; margin: 6px 0; }}
img, .initial {{ width: 100%; aspect-ratio: 3/4; object-fit: cover; border-radius: 8px; }}
.initial {{ display: flex; align-items: center; justify-content: center; font: 90px Impact, sans-serif;
  background: linear-gradient(#5a1418, #0b0d12); }}
.bar {{ background: #f5b914; color: #111; padding: 10px 14px; margin: 12px 0; text-align: center;
  font: 20px Impact, "Arial Narrow", sans-serif; display: flex; justify-content: space-around; gap: 12px; }}
.bar[hidden] {{ display: none; }}
input, select, button {{ width: 100%; padding: 14px; margin: 4px 0; border-radius: 8px; border: 0; font-size: 16px; }}
button {{ background: #e02b2b; color: white; font-weight: bold; }}
table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
td, th {{ padding: 6px 2px; border-bottom: 1px solid #333; text-align: left; }}
/* fight-night theme */
body {{ background: radial-gradient(circle at 0 20%, #5c0b10 0, transparent 45%),
  radial-gradient(circle at 100% 20%, #0b2a6b 0, transparent 45%), #07080b; }}
header {{ text-align: center; border-bottom: 2px solid #d4a62a; margin-bottom: 14px; }}
header small {{ color: #aab; letter-spacing: 3px; text-transform: uppercase; }}
header h1 {{ margin: 6px 0; font-size: 58px; font-style: italic; letter-spacing: 2px; color: #f5c542; }}
header h1 span {{ display: block; font-size: 26px; color: #fff; letter-spacing: 6px; }}
header p {{ color: #f5c542; text-transform: uppercase; letter-spacing: 1px; font-size: 13px; }}
.poster img {{ border: 2px solid #d4a62a; }}
.two .card {{ background: linear-gradient(160deg, #7a0f16, #14161d 75%); border-color: #3a3f4d; }}
.two > div + div .card {{ background: linear-gradient(200deg, #0d3b91, #14161d 75%); }}
.two input:checked + .card {{ border-color: #f5c542; }}
form[action="/bet"] h2 {{ color: #f5c542; letter-spacing: 1px; }}
button {{ background: linear-gradient(#f7d36a, #c9971c); color: #111; text-transform: uppercase; letter-spacing: 2px; }}
section, form.box {{ border: 1px solid #333844; }}
</style>
<main><p class="center" {"hidden" if not message else ""} id="message">{escape(message)}</p>{body}
<p class="center"><small>Unofficial fan game. Play money only.</small></p></main>
<script>
// Total win = placed bets + typed amount x odds
document.querySelectorAll('form[action="/bet"] [name=amount]').forEach(box => box.oninput = () => {{
  box.form.querySelectorAll('.win').forEach(w => {{
    const extra = Math.floor((Number(box.value) || 0) * Number(w.dataset.odds) + 1e-9);
    w.textContent = 'Total win: ' + (Number(w.dataset.placed) + extra);
  }});
}});
// Shrink a chosen photo before it is saved
document.querySelectorAll('input[type=file]').forEach(input => input.onchange = () => {{
  if (!input.files || !input.files[0]) return;
  const button = input.form.querySelector('button'), img = new Image();
  button.disabled = true;
  img.onload = () => {{
    const canvas = document.createElement('canvas'), k = Math.min(1, 720 / img.width, 720 / img.height);
    canvas.width = img.width * k; canvas.height = img.height * k;
    canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
    input.form.photo.value = canvas.toDataURL('image/jpeg', 0.55);
    button.disabled = false;
  }};
  img.onerror = () => {{ alert('That photo could not be read.'); button.disabled = false; }};
  img.src = URL.createObjectURL(input.files[0]);
}});
</script>"""


def game_page(message, user_id=None):
    body = ('<header><small>Unofficial fan game</small><h1>ETFC 003<span>Fight Night Picks</span></h1>'
            '<p>Arada Park &bull; Addis Ababa &bull; Jan 02</p></header>')
    user = db["players"].get(user_id)
    if user:
        body += (
            '<div class="ring two">'
            '<a class="card center" href="/deposit"><b>Deposit</b></a>'
            '<a class="card center" href="/withdraw"><b>Withdraw</b></a>'
            '</div>'
        )
    for fight_id, fight in db["fights"].items():
        if fight["status"] not in ("open", "closed") or not fight.get("poster"):
            continue
        if fight["status"] == "closed":
            controls = '<h2>Betting closed</h2>'
        elif not user:
            controls = '<p class="center"><a href="/account">Log in or sign up to bet</a></p>'
        else:
            controls = (f'<h2>Virtual balance: {user["coins"]}</h2>'
                        '<input type="number" name="amount" min="1" placeholder="Bet amount" required>'
                        '<button>Place bet</button>')
        # poster on top: tap the left or right half, or the name under it
        ask = "" if user else "onchange=\"location.href='/account'\""
        ids = [f"pick{fight_id}-{f}" for f in fight["pair"]]
        zones = "".join(f'<label for="{i}" style="{side}:0"></label>' for i, side in zip(ids, ("left", "right")))
        won = {}  # what this user collects if each fighter wins
        for x in db["bets"]:
            if x["fight"] == fight_id and x["player"] == user_id:
                won[x["fighter"]] = won.get(x["fighter"], 0) + int(x["amount"] * x["odds"])
        count = len({x["player"] for x in db["bets"] if x["fight"] == fight_id})
        places = f'<p class="places">{count} of {MAX_PLAYERS} selected &bull; {max(0, MAX_PLAYERS - count)} left</p>'
        # count only the fights now on the page
        number_of = [k for k, v in db["fights"].items()
                     if v.get("poster") and v["status"] in ("open", "closed")].index(fight_id) + 1
        is_open = fight["status"] == "open"
        status = (f'<div class="status"><b>Fight {number_of}</b><span><i class="light {"on" if is_open else "off"}">'
                  f'</i>{"Betting open" if is_open else "Betting closed"}</span></div>')
        picks = "".join(
            f'<div><input type="radio" id="{i}" name="fighter" value="{f}" required {ask} '
            f'{"disabled" if won and f not in won else "checked" if f in won else ""}>'
            f'<label for="{i}" class="card"><h2>{escape(db["fighters"][f]["name"])}</h2>'
            f'<small>Odds x{odds(fight_id, f)}</small>'
            f'<b class="win" data-odds="{odds(fight_id, f)}" data-placed="{won.get(f, 0)}">'
            f'Total win: {won.get(f, 0)}</b></label></div>'
            for i, f in zip(ids, fight["pair"]))
        body += (f'<form method="post" action="/bet" autocomplete="off">'
                 f'<input type="hidden" name="fight" value="{fight_id}">'
                 f'{status}<div class="poster"><img src="{escape(fight["poster"])}" alt="Fight poster">{zones}</div>'
                 f'<div class="ring two">{picks}</div>{places}{controls}</form>')
    if user:
        picked = {}  # (fight, fighter) -> [amount bet, amount won if he wins]
        for x in db["bets"]:
            if x["player"] == user_id and db["fights"][x["fight"]]["status"] in ("open", "closed"):
                row = picked.setdefault((x["fight"], x["fighter"]), [0, 0])
                row[0] += x["amount"]
                row[1] += int(x["amount"] * x["odds"])
        if picked:
            rows = "".join(f'<tr><td>{escape(db["fighters"][f]["name"])}</td><td>{bet_amount}</td>'
                           f'<td class="green">{win}</td></tr>' for (_, f), (bet_amount, win) in picked.items())
            body += (f'<section><b>My picks ({len(picked)})</b><table><tr><th>Fighter</th><th>Bet</th><th>Win</th></tr>'
                     f'{rows}<tr><th>Total</th><th>{sum(v[0] for v in picked.values())}</th>'
                     f'<th class="green">{sum(v[1] for v in picked.values())}</th></tr></table></section>')

        mine = [q for q in db.get("requests", {}).values() if q["player"] == user_id]
        history = "".join(
            f'<tr><td>{escape(q.get("kind", "deposit").title())}</td>'
            f'<td>{q["amount"]}</td><td>{escape(q["status"])}</td></tr>'
            for q in reversed(mine[-10:])
        )
        body += (
            '<section><b>Balance requests</b><p><a href="/deposit">Open deposit page</a> &bull; '
            '<a href="/withdraw">Open withdrawal page</a></p>'
            '<table><tr><th>Type</th><th>Amount</th><th>Status</th></tr>'
            f'{history}</table></section>'
        )
        body += (f'<p class="center">{escape(user["name"])}</p><form method="post" action="/logout">'
                 '<button>Log out</button></form>')
    body += '<p class="center"><a href="/admin">Admin</a></p>'
    return layout(message, body)



def balance_page(message, user_id, kind):
    user = db["players"].get(user_id)
    if not user:
        return layout(message, '<h1>Log in first</h1><p class="center"><a href="/account">Log in or sign up</a></p>')
    settings = db.setdefault("settings", {})
    if kind == "deposit":
        agent_name = escape(settings.get("deposit_agent_name", "Not set by admin"))
        agent_phone = escape(settings.get("deposit_agent_phone", "Not set by admin"))
        agent = (f'<section><b>Deposit agent</b><p>Name: {agent_name}</p>'
                 f'<p>Phone: <span id="agent-phone">{agent_phone}</span></p>'
                 "<button type='button' onclick=\"navigator.clipboard.writeText(document.getElementById('agent-phone').textContent).then(()=>alert('Phone number copied'))\">Copy phone number</button></section>")
        form = ('<form method="post" action="/request" class="box">'
                '<b>Test deposit (virtual balance)</b>'
                '<input type="hidden" name="kind" value="deposit">'
                '<input type="hidden" name="photo">'
                '<input type="number" name="amount" min="1" max="1000000" placeholder="Amount" required>'
                '<label>Upload deposit proof screenshot</label>'
                '<input type="file" accept="image/*" required>'
                '<button>Send deposit request</button></form>')
        heading = "Deposit"
        form = agent + form
    else:
        form = ('<form method="post" action="/request" class="box">'
                '<b>Test withdrawal (virtual balance)</b>'
                '<input type="hidden" name="kind" value="withdrawal">'
                '<input type="text" name="recipient_name" maxlength="60" placeholder="Recipient full name" required>'
                '<input type="tel" name="recipient_phone" maxlength="20" placeholder="Recipient phone number" required>'
                '<input type="number" name="amount" min="1" max="1000000" placeholder="Amount" required>'
                '<button>Send withdrawal request</button></form>')
        heading = "Withdraw"
    return layout(message, f'<h1>{heading}</h1><p class="center">Virtual balance: {user["coins"]}</p>'
                  + form + '<p class="center"><a href="/">Back to fighters</a></p>')


def account_page(message):
    fields = ('<input type="tel" name="phone" placeholder="Phone number (09...)" required>'
              '<input type="password" name="password" placeholder="Password" required>')
    return layout(message, '<h1>Log in</h1><form method="post" action="/account" class="box">' + fields
                  + '<button name="action" value="login">Log in</button>'
                    '<button name="action" value="signup">Create account</button></form>'
                    '<p class="center"><a href="/">Back</a></p>')


def admin_form(action, title, fields, button):
    return (f'<form method="post" action="/admin" class="box"><b>{title}</b>'
            f'<input type="hidden" name="key" value="{SESSION}">'
            f'<input type="hidden" name="action" value="{action}">{fields}<button>{button}</button></form>')


def admin_page(message, query):
    photo_field = '<input type="hidden" name="photo"><input type="file" accept="image/*">'
    player_fields = (f'<select name="player">{options(names("players"))}</select>'
                     '<input type="number" name="amount" min="1" placeholder="Amount" required>')
    body = '<h1>Admin</h1><p><a href="/">Back to game</a></p>'

    waiting = [(k, q) for k, q in db.get("requests", {}).items() if q["status"] == "waiting"]
    body += f'<h2>Requests waiting: {len(waiting)}</h2>'
    body += '<p>Showing the 5 newest waiting requests to keep the admin page fast on phones.</p>'
    for key, item in reversed(waiting[-5:]):
        kind = item.get("kind", "deposit")
        title = escape(
            f'{kind.title()} - {db["players"][item["player"]]["name"]}: {item["amount"]}'
        )
        hidden = f'<input type="hidden" name="request" value="{key}">'
        body += f'<section><b>{title}</b>'
        if kind == "withdrawal":
            body += (f'<p>Recipient: {escape(item.get("recipient_name", ""))}</p>'
                     f'<p>Recipient phone: {escape(item.get("recipient_phone", ""))}</p>')
        if kind == "deposit" and item.get("proof"):
            body += (
                '<p>Deposit payment proof:</p>'
                f'<a href="{escape(item["proof"])}" target="_blank">'
                f'<img loading="lazy" decoding="async" src="{escape(item["proof"])}" '
                'style="width:100%;max-width:320px;height:auto" '
                'alt="Deposit payment proof"></a>'
            )
        body += admin_form("confirm", "Approve request", hidden, "Approve")
        body += admin_form("reject", "Reject request", hidden, "Reject")
        body += '</section>'

    settings = db.setdefault("settings", {})
    agent_fields = (f'<input name="agent_name" placeholder="Deposit agent name" value="{escape(settings.get("deposit_agent_name", ""))}" required>'
                    f'<input name="agent_phone" placeholder="Deposit agent phone number" value="{escape(settings.get("deposit_agent_phone", ""))}" required>')
    body += admin_form("save_agent", "Deposit agent contact (shown to players)", agent_fields, "Save agent contact")
    body += admin_form("add_coins", "Add virtual balance", player_fields, "Add")
    body += admin_form("remove_coins", "Remove virtual balance", player_fields, "Remove")
    body += admin_form("reset_password", "Reset a user's password",
                       f'<select name="player">{options(names("players"))}</select>'
                       '<input name="password" placeholder="New password" required minlength="6">', "Reset")
    users = "".join(f'<tr><td>{escape(p["name"])}</td><td>{p["coins"]}</td></tr>' for p in db["players"].values())
    body += f'<section><b>Users</b><table><tr><th>Phone</th><th>Balance</th></tr>{users}</table></section>'
    live = [(k, " vs ".join(db["fighters"][f]["name"] for f in v["pair"]))
            for k, v in db["fights"].items() if v["status"] in ("open", "closed")]
    body += admin_form("poster", "Fighters poster",
                       f'<select name="fight"><option value="">New fight</option>{options(live)}</select>' + photo_field
                       + '<input name="left" placeholder="Name of LEFT fighter" required maxlength="30">'
                       + '<input name="right" placeholder="Name of RIGHT fighter" required maxlength="30">',
                       "Save")
    for fight_id, fight in db["fights"].items():
        if fight["status"] not in ("open", "closed"):
            continue
        pair = [(f, db["fighters"][f]["name"]) for f in fight["pair"]]
        title = escape(f"{pair[0][1]} vs {pair[1][1]} ({fight['status']})")
        hidden = f'<input type="hidden" name="fight" value="{fight_id}">'
        boxes = "".join(
            f'<label>{escape(name)} (now x{odds(fight_id, f)})<input name="{side}" inputmode="decimal" '
            f'value="{fight.get("odds", {}).get(f, "")}" placeholder="Automatic"></label>'
            for side, (f, name) in zip(("left", "right"), pair))
        body += admin_form("set_odds", "Edit odds: " + title, hidden + boxes, "Save odds")
        body += admin_form("settle", title,
                           hidden + f'<select name="winner" required><option value="">Winner</option>{options(pair)}</select>',
                           "Pay winners")
        if fight["status"] == "open":
            body += admin_form("close", title, hidden, "Close betting")
        body += admin_form("cancel", title, hidden, "Cancel and refund")

    body += admin_form("delete_old", "Old fights (paid or cancelled)", "", "Delete old fights")

    kind, who = query.get("kind", ""), query.get("who", "")
    shown = [e for e in db["log"] if kind in ("", e["kind"]) and who in ("", e["player"])]
    kinds = ["request", "withdrawal_request", "withdrawal_confirmed",
             "rejected", "added", "removed", "bet", "win", "refund"]
    totals = "".join(f"<tr><td>{k}</td><td>{sum(e['amount'] for e in shown if e['kind'] == k)}</td></tr>"
                     for k in kinds)
    rows = "".join(f"<tr><td>{e['time']}</td><td>{escape(e['player'])}</td><td>{e['kind']}</td>"
                   f"<td>{e['amount']}</td></tr>" for e in reversed(shown))
    players = sorted({e["player"] for e in db["log"]})
    body += ('<form class="box" action="/admin"><b>History filter</b>'
             f'<select name="kind"><option value="">All types</option>{options([(k, k) for k in kinds], kind)}</select>'
             f'<select name="who"><option value="">All players</option>{options([(p, p) for p in players], who)}</select>'
             '<button>Filter</button></form>'
             f'<section><b>Totals</b><table>{totals}</table></section>'
             f'<section><table><tr><th>Time</th><th>Player</th><th>Type</th><th>Amount</th></tr>{rows}</table></section>')
    return layout(message, body)


def login_page(message=""):
    return layout(message, '<h1>Admin login</h1><form method="post" action="/login" class="box">'
                           '<input type="password" name="pin" placeholder="PIN" required><button>Enter</button></form>')


class Handler(BaseHTTPRequestHandler):
    def logged_in(self):
        return f"admin={SESSION}" in self.headers.get("Cookie", "")

    def user(self):
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == "user":
                return value, USERS.get(value)
        return "", None

    def show(self, html):
        body = html.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def go(self, path, message="", cookie=""):
        self.send_response(303)
        self.send_header("Location", path + ("?" + urlencode({"m": message}) if message else ""))
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/admin":
            self.show(admin_page(query.get("m", ""), query) if self.logged_in() else login_page(query.get("m", "")))
        elif url.path == "/account":
            self.show(account_page(query.get("m", "")))
        elif url.path in ("/deposit", "/withdraw"):
            self.show(balance_page(query.get("m", ""), self.user()[1], url.path[1:]))
        else:
            self.show(game_page(query.get("m", ""), self.user()[1]))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        if length > 3_000_000:
            return self.send_error(413)
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
        if self.path == "/login":
            if form.get("pin") == ADMIN_PIN:
                return self.go("/admin", cookie=f"admin={SESSION}; HttpOnly; SameSite=Strict")
            return self.go("/admin", "Wrong PIN.")
        if self.path == "/account":
            try:
                player_id = account(form)
            except ValueError as error:
                return self.go("/account", str(error))
            token = secrets.token_hex(16)
            USERS[token] = player_id
            return self.go("/", cookie=f"user={token}; HttpOnly; SameSite=Strict")
        if self.path == "/logout":
            USERS.pop(self.user()[0], None)
            return self.go("/")
        if self.path in ("/bet", "/request"):
            form["player"] = self.user()[1]  # users can only bet from their own balance
            if not form["player"]:
                return self.go("/account", "Log in first.")
        is_admin = self.path == "/admin"
        if is_admin and not (self.logged_in() and form.get("key") == SESSION):
            return self.go("/admin", "Please log in again.")
        try:
            message = admin(form) if is_admin else request_balance(form) if self.path == "/request" else bet(form)
            save()
        except ValueError as error:
            message = str(error)
        destination = "/admin" if is_admin else ("/deposit" if form.get("kind") == "deposit" else "/withdraw" if form.get("kind") == "withdrawal" else "/")
        self.go(destination, message)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    print("ETFC 003 server starting...")
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.serve_forever()
