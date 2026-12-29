"""Local, durable one-operator incident log. Never controls AWS or the game."""
import os
import re
import smtplib
import sqlite3
import ssl
from email.message import EmailMessage

CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{2,47}")
OWNER = {"host": "R2", "network": "R3", "world": "R4"}
SCHEMA = """
CREATE TABLE log(id INTEGER PRIMARY KEY, at REAL, op TEXT, ref TEXT);
CREATE TABLE control(id INTEGER PRIMARY KEY CHECK(id=1), sid TEXT, incident TEXT,
                     held INTEGER, first_ok REAL, marker TEXT, last_tick REAL, highest INTEGER);
CREATE TABLE claim(resource TEXT PRIMARY KEY, operator TEXT, outcome TEXT);
CREATE TABLE alarm(id INTEGER PRIMARY KEY, detected REAL, code TEXT, level TEXT,
                   owner TEXT, cleared REAL, ack REAL, escalation REAL, delivery TEXT);
CREATE UNIQUE INDEX active ON alarm(code) WHERE cleared IS NULL;
"""


def code(s):
    if (not isinstance(s, str) or not CODE.fullmatch(s)
            or re.fullmatch("CON|NUL|AUX|PRN|COM[0-9]|LPT[0-9]", s, re.I)):
        raise ValueError("Use an anonymous 3-48 character reference")
    return s


def journal(path, sid, create=None):
    name = path / "incident.sqlite3"
    code(sid)
    if create is not None:
        code(create)
        path.mkdir(parents=True, exist_ok=False)
        name.touch(exist_ok=False, mode=0o600)
    con = sqlite3.connect(name.resolve().as_uri() + "?mode=rw", uri=True, timeout=3)
    con.row_factory = sqlite3.Row
    try:
        if create is not None:
            con.executescript(SCHEMA)
            with con:
                con.execute("INSERT INTO control VALUES(1,?,?,0,NULL,NULL,NULL,0)", (sid, create))
        if con.execute("SELECT sid FROM control WHERE id=1").fetchone()[0] != sid:
            raise ValueError("Wrong session")
        return con
    except Exception:
        con.close()
        raise


def mutate(db, op, when, ref, resource=None, by=None, outcome=None, event=None):
    code(ref)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if op == "ack":
            if by not in ("R1", "R2", "R3", "R4", "R5"):
                raise ValueError("Independent read-back required")
            updated = db.execute("UPDATE alarm SET ack=? WHERE id=? AND ack IS NULL AND detected<=?",
                                 (when, event, when))
            if not updated.rowcount:
                raise ValueError("Unknown, future or previously acknowledged event")
            op += f":{event}:{by}"
        elif op == "hold":
            db.execute("UPDATE control SET held=1")
        elif op == "manual":
            if by != "R1" or not db.execute("SELECT held FROM control").fetchone()[0]:
                raise ValueError("R1 review required")
            db.execute("UPDATE control SET held=0")
            op += ":R1"
        elif op in ("claim", "result"):
            if not by or OWNER.get(resource) != by:
                raise ValueError("Wrong resource owner")
            if op == "claim":
                if db.execute("SELECT held FROM control").fetchone()[0]:
                    raise ValueError("Local maintenance hold")
                # Atomic, single-use reservation. Manual release never deletes it.
                db.execute("INSERT INTO claim VALUES(?,?,?)", (resource, by, "pending"))
            else:
                if outcome not in ("ok", "failed", "unknown"):
                    raise ValueError("Outcome required")
                if not db.execute("UPDATE claim SET outcome=? WHERE resource=? AND outcome='pending'",
                                  (outcome, resource)).rowcount:
                    raise ValueError("No pending claim")
                if outcome != "ok":
                    db.execute("UPDATE control SET held=1")
            op += f":{resource}:{by}:{outcome or 'pending'}"
        else:
            raise ValueError("Unknown action")
        db.execute("UPDATE control SET first_ok=NULL,marker=NULL")
        db.execute("INSERT INTO log(at,op,ref) VALUES(?,?,?)", (when, op, ref))


def alerts(db, now, problems):
    """Persist before presenting. A cleared signal still needs read-back."""
    pending = []
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = {r["code"]: r for r in db.execute("SELECT * FROM alarm WHERE cleared IS NULL")}
        for key, row in current.items():
            if problems.get(key) != (row["level"], row["owner"]):
                db.execute("UPDATE alarm SET cleared=? WHERE id=?", (now, row["id"]))
        for key, (level, owner) in sorted(problems.items()):
            if level != "P2":
                continue
            item = db.execute("INSERT OR IGNORE INTO alarm(detected,code,level,owner,delivery)"
                              " VALUES(?,?,?,?,?)", (now, key, level, owner, "local"))
            if item.rowcount:
                pending.append((item.lastrowid, key, owner))
        overdue = list(db.execute("SELECT id FROM alarm WHERE ack IS NULL AND escalation IS NULL"
                                  " AND detected<=?", (now - 30,)))
        for row in overdue:
            db.execute("UPDATE alarm SET escalation=? WHERE id=?", (now, row["id"]))
            pending.append((row["id"], "readback_overdue", "R1"))
    return pending


def mail_setup():
    """Independent TLS SMTP relay only when explicitly enabled. Do not store secrets."""
    values = [os.environ[k] for k in ("R6_MAIL_HOST", "R6_MAIL_FROM", "R6_MAIL_TO",
                                      "R6_MAIL_USER", "R6_MAIL_PASSWORD")]
    host, sender, recipient, login, pw = values
    if (not re.fullmatch(r"[a-zA-Z0-9.-]+", host) or not login or not pw
            or not all(re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+", v)
                       for v in (sender, recipient))):
        raise ValueError("Invalid independent relay configuration")
    return values


def notify(items, config=None):
    """No cloud API or user data. Transport acceptance never counts as a human ACK."""
    status = "local"
    if items and config is not None:
        try:
            host, sender, recipient, login, pw = config
            msg = EmailMessage()
            msg["From"], msg["To"] = sender, recipient
            msg["Subject"] = "G4 R6 | P2 | request phone read-back"
            msg.set_content("\n".join(f"Event {n} / {kind} / {owner}" for n, kind, owner in items))
            with smtplib.SMTP_SSL(host, 465, context=ssl.create_default_context(), timeout=4) as relay:
                relay.login(login, pw)
                if relay.send_message(msg):
                    raise OSError("refused")
            status = "relay_accepted"
        except Exception:
            status = "relay_error_call_now"
    return status


def pending(db):
    return [r[0] for r in db.execute("SELECT id FROM alarm WHERE ack IS NULL ORDER BY id")]


def clear_for_review(db, now, marker, last_ok, eligible):
    """Only offer R1 a review after a continuous, witnessed 60s. Never close."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        ctrl = db.execute("SELECT * FROM control").fetchone()
        blockers = list(db.execute("SELECT resource FROM claim WHERE outcome!='ok'"))
        allowed = eligible and not (ctrl["held"] or blockers or pending(db))
        first = ctrl["first_ok"]
        if not allowed:
            first = None
        elif (first is None or ctrl["marker"] != marker or ctrl["last_tick"] is None
              or not 0 <= now - ctrl["last_tick"] <= 15):
            first = now
        db.execute("UPDATE control SET first_ok=?,marker=?,last_tick=?", (first, marker, now))
        return first is not None and last_ok is not None and last_ok - first >= 60

